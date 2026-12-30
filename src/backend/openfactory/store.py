"""SQLite-backed repositories for runs, events, and interrupts.

The store is deliberately small and explicit. Every write goes through one
asyncio lock so we get a consistent per-run event sequence without relying on a
second process. Reads use short-lived connections (WAL allows them alongside the
writer).
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import aiosqlite

from .db import connect, init_db
from .models import (
    GATE_CANCEL,
    GATE_CONTINUE,
    Event,
    Interrupt,
    InterruptKind,
    InterruptStatus,
    IssueLink,
    ModelChoice,
    QualityException,
    QualityExceptionCreate,
    Run,
    RunCreate,
    RunStatus,
    RunWorkflow,
    SystemEvent,
    UsageWindow,
    utcnow,
)
from .scheduling import StepClocks, catch_up, charge


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:20]}"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _issue_links_from_db(value: str | None) -> list[IssueLink]:
    """Decode the JSON `issue_links` column; tolerate garbage rows."""
    if not value:
        return []
    try:
        items = json.loads(value)
    except ValueError:
        return []
    if not isinstance(items, list):
        return []
    links: list[IssueLink] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            links.append(IssueLink.model_validate(item))
        except ValueError:
            continue
    return links


def _issue_links_to_db(value) -> str:
    """Encode issue links (models or plain dicts) for the JSON column."""
    items: list[dict] = []
    for item in value or []:
        if isinstance(item, IssueLink):
            items.append(item.model_dump(mode="json"))
        elif isinstance(item, dict):
            items.append(item)
    return json.dumps(items)


def _run_from_row(row: aiosqlite.Row) -> Run:
    try:
        workflow = RunWorkflow(row["workflow"])
    except ValueError:
        workflow = RunWorkflow.IMPLEMENT
    return Run(
        id=row["id"],
        status=RunStatus(row["status"]),
        task=row["task"],
        workflow=workflow,
        repo=row["repo"],
        issue=row["issue"],
        issue_links=_issue_links_from_db(row["issue_links"]),
        branch=row["branch"],
        commit_sha=row["commit_sha"],
        base_sha=row["base_sha"],
        plan=row["plan"],
        summary=row["summary"],
        error=row["error"],
        pr_url=row["pr_url"],
        pr_number=row["pr_number"],
        pr_state=row["pr_state"],
        merged_sha=row["merged_sha"],
        awaiting_interrupt_id=row["awaiting_interrupt_id"],
        cancel_requested=bool(row["cancel_requested"]),
        excepted_findings=row["excepted_findings"],
        created_at=_dt(row["created_at"]),
        updated_at=_dt(row["updated_at"]),
        started_at=_dt(row["started_at"]),
        finished_at=_dt(row["finished_at"]),
        resume=bool(row["resume"]),
        resume_interrupt_id=row["resume_interrupt_id"],
        resume_verify=bool(row["resume_verify"]) if "resume_verify" in row.keys() else False,
        continue_checkpoint=bool(row["continue_checkpoint"]),
        computing_seconds=row["computing_seconds"],
        scheduling_time=row["scheduling_time"],
    )


def _event_from_row(row: aiosqlite.Row) -> Event:
    return Event(
        id=row["id"],
        run_id=row["run_id"],
        seq=row["seq"],
        type=row["type"],
        level=row["level"],
        message=row["message"],
        data=json.loads(row["data"] or "{}"),
        created_at=_dt(row["created_at"]),
    )


def _system_event_from_row(row: aiosqlite.Row) -> SystemEvent:
    return SystemEvent(
        id=row["id"],
        created_at=_dt(row["created_at"]),
        kind=row["kind"],
        level=row["level"],
        source=row["source"],
        message=row["message"],
        run_id=row["run_id"],
        data=json.loads(row["data"] or "{}"),
    )


def _interrupt_from_row(row: aiosqlite.Row) -> Interrupt:
    return Interrupt(
        id=row["id"],
        run_id=row["run_id"],
        kind=InterruptKind(row["kind"]),
        title=row["title"],
        body=row["body"],
        payload=json.loads(row["payload"] or "{}"),
        status=InterruptStatus(row["status"]),
        response=row["response"],
        # Databases created before the escalation prompt carry no column;
        # tolerate their rows rather than failing every read.
        prompt=row["prompt"] if "prompt" in row.keys() else None,
        created_at=_dt(row["created_at"]),
        answered_at=_dt(row["answered_at"]),
    )


async def _insert_exceptions(
    conn: aiosqlite.Connection, repo: str, items: list[QualityExceptionCreate]
) -> list[QualityException]:
    now = utcnow()
    created = [
        QualityException(**item.model_dump(), id=_new_id("qex"), created_at=now) for item in items
    ]
    await conn.executemany(
        "INSERT INTO quality_exceptions (id, repo, scope, rule, file, fingerprint, path, "
        "reason, expires_on, created_at) VALUES (:id, :repo, :scope, :rule, :file, "
        ":fingerprint, :path, :reason, :expires_on, :created_at)",
        [{**item.model_dump(mode="json"), "repo": repo} for item in created],
    )
    return created


@dataclass
class _RunOutcome:
    """What `Store.finish_run` accepts beside the status."""

    summary: str | None = None
    error: str | None = None
    branch: str | None = None
    commit_sha: str | None = None
    base_sha: str | None = None
    pr_url: str | None = None
    pr_number: int | None = None
    pr_state: str | None = None
    merged_sha: str | None = None
    issue_links: list | None = None


@dataclass
class _EventFields:
    """What `Store.append_event` accepts beside the run and type."""

    message: str | None = None
    level: str = "info"
    data: dict[str, Any] | None = None


@dataclass
class _SystemEventFields(_EventFields):
    """What `Store.append_system_event` accepts beside the kind."""

    source: str | None = None
    run_id: str | None = None


@dataclass
class _InterruptFields:
    """What `Store.create_interrupt` accepts beside run, kind, and title."""

    body: str | None = None
    payload: dict[str, Any] | None = None


class Store:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._write_lock = asyncio.Lock()
        self._clocks = StepClocks()

    async def init(self) -> None:
        await init_db(self.db_path)

    async def _read_one(self, query: str, params: tuple[Any, ...] = ()) -> aiosqlite.Row | None:
        async with connect(self.db_path) as conn:
            cursor = await conn.execute(query, params)
            return await cursor.fetchone()

    async def _read_all(self, query: str, params: tuple[Any, ...] = ()) -> list[aiosqlite.Row]:
        async with connect(self.db_path) as conn:
            cursor = await conn.execute(query, params)
            return list(await cursor.fetchall())

    # ── runs ────────────────────────────────────────────────────────────────

    async def create_run(self, payload: RunCreate) -> Run:
        now = utcnow()
        run = Run(
            id=_new_id("run"),
            status=RunStatus.QUEUED,
            task=payload.task,
            workflow=payload.workflow,
            repo=payload.repo,
            issue=payload.issue,
            created_at=now,
            updated_at=now,
        )
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO runs (id, status, task, workflow, repo, issue, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run.id,
                    run.status.value,
                    run.task,
                    run.workflow.value,
                    run.repo,
                    run.issue,
                    _iso(run.created_at),
                    _iso(run.updated_at),
                ),
            )
            run.scheduling_time = await catch_up(conn, run.id, self._clocks)
            await conn.commit()
        return run

    async def get_run(self, run_id: str) -> Run | None:
        row = await self._read_one("SELECT * FROM runs WHERE id = ?", (run_id,))
        return _run_from_row(row) if row else None

    async def list_runs(self, status: RunStatus | None = None, limit: int = 100) -> list[Run]:
        if status is None:
            rows = await self._read_all(
                "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        else:
            rows = await self._read_all(
                "SELECT * FROM runs WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status.value, limit),
            )
        return [_run_from_row(row) for row in rows]

    async def claim_next(self) -> Run | None:
        """Atomically move the next queued run to running.

        That is the one with the lowest scheduling time, oldest first on a tie.
        """
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                "SELECT * FROM runs WHERE status = ? "
                "ORDER BY scheduling_time ASC, created_at ASC LIMIT 1",
                (RunStatus.QUEUED.value,),
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            now = utcnow()
            await conn.execute(
                "UPDATE runs SET status = ?, updated_at = ?, started_at = COALESCE(started_at, ?) "
                "WHERE id = ?",
                (RunStatus.RUNNING.value, _iso(now), _iso(now), row["id"]),
            )
            await conn.commit()
            refreshed = _run_from_row(row)
            refreshed.status = RunStatus.RUNNING
            refreshed.updated_at = now
            refreshed.started_at = _dt(row["started_at"]) or now
            return refreshed

    # ── computing time ──────────────────────────────────────────────────────

    def start_clock(self, run_id: str) -> None:
        """Count the run's computing time from now."""
        self._clocks.start(run_id)

    async def stop_clock(self, run_id: str) -> None:
        """Persist the time counted since the last step and stop counting."""
        async with self._write_lock, connect(self.db_path) as conn:
            await charge(conn, run_id, self._clocks.stop(run_id))
            await conn.commit()

    async def yield_run(self, run_id: str) -> bool:
        """At a step boundary, requeue the run if a queued one is due first.

        True when it yielded: a queued run has a strictly lower scheduling
        time and no cancellation is pending. The step's time is persisted
        either way.
        """
        async with self._write_lock, connect(self.db_path) as conn:
            await charge(conn, run_id, self._clocks.lap(run_id))
            cursor = await conn.execute(
                "UPDATE runs SET status = ?, continue_checkpoint = 1, updated_at = ? "
                "WHERE id = ? AND status = ? AND cancel_requested = 0 AND EXISTS "
                "(SELECT 1 FROM runs AS other WHERE other.status = ? "
                "AND other.scheduling_time < runs.scheduling_time)",
                (
                    RunStatus.QUEUED.value,
                    _iso(utcnow()),
                    run_id,
                    RunStatus.RUNNING.value,
                    RunStatus.QUEUED.value,
                ),
            )
            await conn.commit()
        yielded = cursor.rowcount == 1
        if yielded:
            self._clocks.stop(run_id)
        return yielded

    async def _join_queue(self, run_id: str) -> None:
        """Apply the late-joiner rule before a waiting run is requeued."""
        async with self._write_lock, connect(self.db_path) as conn:
            await catch_up(conn, run_id, self._clocks)
            await conn.commit()

    async def update_run(self, run_id: str, **fields: Any) -> Run | None:
        allowed = {
            "status",
            "branch",
            "commit_sha",
            "base_sha",
            "summary",
            "error",
            "issue_links",
            "pr_url",
            "pr_number",
            "pr_state",
            "merged_sha",
            "awaiting_interrupt_id",
            "cancel_requested",
            "resume",
            "resume_interrupt_id",
            "resume_verify",
            "continue_checkpoint",
            "computing_seconds",
            "scheduling_time",
            "excepted_findings",
            "started_at",
            "finished_at",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"cannot update fields: {sorted(unknown)}")

        values: dict[str, Any] = {"updated_at": _iso(utcnow())}
        for key, value in fields.items():
            if isinstance(value, RunStatus):
                value = value.value
            if isinstance(value, datetime):
                value = _iso(value)
            if isinstance(value, bool):
                value = int(value)
            if key == "issue_links":
                value = _issue_links_to_db(value)
            values[key] = value

        assignments = ", ".join(f"{key} = ?" for key in values)
        params = (*values.values(), run_id)
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute(f"UPDATE runs SET {assignments} WHERE id = ?", params)
            await conn.commit()
        return await self.get_run(run_id)

    async def requeue_for_resume(self, run_id: str, interrupt_id: str) -> None:
        await self._join_queue(run_id)
        await self.update_run(
            run_id,
            status=RunStatus.QUEUED,
            resume=True,
            resume_interrupt_id=interrupt_id,
            resume_verify=False,
            awaiting_interrupt_id=None,
        )

    async def requeue_for_verification(self, run_id: str) -> Run | None:
        """Requeue a cancelled escalation run for rebase+gate verification only."""
        await self._join_queue(run_id)
        return await self.update_run(
            run_id,
            status=RunStatus.QUEUED,
            cancel_requested=False,
            resume=False,
            resume_interrupt_id=None,
            resume_verify=True,
            awaiting_interrupt_id=None,
            error=None,
            finished_at=None,
        )

    async def finish_run(self, run_id: str, status: RunStatus, **outcome: Any) -> Run | None:
        """Move a run to a terminal status; `outcome` holds `_RunOutcome`'s fields."""
        result = _RunOutcome(**outcome)
        fields: dict[str, Any] = {
            "status": status,
            "summary": result.summary,
            "error": result.error,
            "branch": result.branch,
            "commit_sha": result.commit_sha,
            "finished_at": utcnow(),
            "awaiting_interrupt_id": None,
            # A terminal run has nothing left to stop; a pending request
            # would otherwise read as "still cancelling".
            "cancel_requested": False,
            "resume": False,
            "resume_interrupt_id": None,
            "resume_verify": False,
            "continue_checkpoint": False,
        }
        # Preserve pull-request metadata when a run fails or is cancelled after
        # publishing; only overwrite it when the caller has a new value.
        # The same holds for the issues the plan workflow filed: persisted when
        # the caller reports them, preserved otherwise.
        for key in ("base_sha", "pr_url", "pr_number", "pr_state", "merged_sha", "issue_links"):
            value = getattr(result, key)
            if value is not None:
                fields[key] = value
        return await self.update_run(run_id, **fields)

    async def request_cancel(self, run_id: str) -> Run | None:
        """Ask a run to stop. Queued and paused runs stop immediately.

        A running run is only flagged: each node honors the flag on entry and
        the runner's watcher interrupts the graph mid-node. A
        terminal run is returned unchanged — there is nothing left to stop,
        and setting the flag would make a finished run read as "cancelling".
        """
        # One transaction: neither a claim nor a yield can slip in between
        # reading the status and acting on it.
        now = _iso(utcnow())
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                "UPDATE runs SET status = ?, error = ?, updated_at = ?, finished_at = ?, "
                "awaiting_interrupt_id = NULL, cancel_requested = 0, resume = 0, "
                "resume_interrupt_id = NULL, resume_verify = 0, continue_checkpoint = 0 "
                "WHERE id = ? AND status IN (?, ?)",
                (
                    RunStatus.CANCELLED.value,
                    "cancelled by user",
                    now,
                    now,
                    run_id,
                    RunStatus.QUEUED.value,
                    RunStatus.NEEDS_INPUT.value,
                ),
            )
            stopped = cursor.rowcount == 1
            await conn.execute(
                "UPDATE runs SET cancel_requested = 1, updated_at = ? "
                "WHERE id = ? AND status = ?",
                (now, run_id, RunStatus.RUNNING.value),
            )
            await conn.commit()
        if stopped:
            await self.cancel_pending_interrupts(run_id)
        return await self.get_run(run_id)

    async def is_cancel_requested(self, run_id: str) -> bool:
        row = await self._read_one(
            "SELECT cancel_requested FROM runs WHERE id = ?", (run_id,)
        )
        return bool(row and row["cancel_requested"])

    async def fail_stale_running(self) -> int:
        """Mark runs left in `running` by a previous process as failed."""
        count, _ = await self.fail_stale_running_detailed()
        return count

    async def fail_stale_running_detailed(self) -> tuple[int, list[str]]:
        """Same recovery as `fail_stale_running`, plus the affected run ids.

        The ids let startup record which runs were interrupted by a restart;
        the status transition itself is unchanged.
        """
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                "SELECT id FROM runs WHERE status = ? ORDER BY created_at ASC",
                (RunStatus.RUNNING.value,),
            )
            ids = [row["id"] for row in await cursor.fetchall()]
            count = len(ids)
            if count:
                now = _iso(utcnow())
                await conn.execute(
                    "UPDATE runs SET status = ?, error = ?, updated_at = ?, finished_at = ? "
                    "WHERE status = ?",
                    (
                        RunStatus.FAILED.value,
                        "backend restarted while the run was executing",
                        now,
                        now,
                        RunStatus.RUNNING.value,
                    ),
                )
                await conn.commit()
        return count, ids

    # ── events ──────────────────────────────────────────────────────────────

    async def append_event(self, run_id: str, type: str, **fields: Any) -> Event:
        """Append a run event; `fields` holds `_EventFields`'s."""
        event = _EventFields(**fields)
        now = utcnow()
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM events WHERE run_id = ?", (run_id,)
            )
            (seq,) = await cursor.fetchone()
            cursor = await conn.execute(
                """
                INSERT INTO events (run_id, seq, type, level, message, data, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    seq,
                    type,
                    event.level,
                    event.message,
                    json.dumps(event.data or {}),
                    _iso(now),
                ),
            )
            await conn.commit()
            event_id = cursor.lastrowid
        return Event(
            id=event_id,
            run_id=run_id,
            seq=seq,
            type=type,
            level=event.level,
            message=event.message,
            data=event.data or {},
            created_at=now,
        )

    async def list_events(self, run_id: str, after_id: int = 0, limit: int = 1000) -> list[Event]:
        rows = await self._read_all(
            "SELECT * FROM events WHERE run_id = ? AND id > ? ORDER BY id ASC LIMIT ?",
            (run_id, after_id, limit),
        )
        return [_event_from_row(row) for row in rows]

    # ── quality reports ─────────────────────────────────────────────────────

    async def save_quality_report(self, run_id: str, report: str) -> None:
        """Keep the run's latest failing report; a later pass leaves it."""
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute(
                "INSERT OR REPLACE INTO quality_reports VALUES (?, ?, ?)",
                (run_id, report, _iso(utcnow())),
            )
            await conn.commit()

    async def get_quality_report(self, run_id: str) -> str | None:
        row = await self._read_one(
            "SELECT report FROM quality_reports WHERE run_id = ?", (run_id,)
        )
        return row["report"] if row else None

    # ── quality exceptions ──────────────────────────────────────────────────
    # Written only on a human's request: no run or agent output reaches these.

    async def add_quality_exception(
        self, repo: str, item: QualityExceptionCreate
    ) -> QualityException:
        async with self._write_lock, connect(self.db_path) as conn:
            (created,) = await _insert_exceptions(conn, repo, [item])
            await conn.commit()
        return created

    async def list_quality_exceptions(self, repo: str) -> list[QualityException]:
        rows = await self._read_all(
            "SELECT * FROM quality_exceptions WHERE repo = ? ORDER BY created_at, id", (repo,)
        )
        return [
            QualityException.model_validate({k: row[k] for k in row.keys() if k != "repo"})
            for row in rows
        ]

    async def delete_quality_exception(self, repo: str, exception_id: str) -> bool:
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                "DELETE FROM quality_exceptions WHERE repo = ? AND id = ?", (repo, exception_id)
            )
            await conn.commit()
        return cursor.rowcount > 0

    async def grant_quality_exceptions(
        self,
        run_id: str,
        interrupt_id: str,
        repo: str,
        items: list[QualityExceptionCreate],
    ) -> Interrupt | None:
        """Answer a pending escalation with Continue and store its grant, all or none."""
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                "UPDATE interrupts SET status = ?, response = ?, answered_at = ?, "
                "payload = json_set(payload, '$.granted', json('true')) "
                "WHERE id = ? AND run_id = ? AND status = ?",
                (
                    InterruptStatus.ANSWERED.value,
                    GATE_CONTINUE,
                    _iso(utcnow()),
                    interrupt_id,
                    run_id,
                    InterruptStatus.PENDING.value,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("interrupt is not pending")
            await _insert_exceptions(conn, repo, items)
            await conn.commit()
        await self.requeue_for_resume(run_id, interrupt_id)
        return await self.get_interrupt(interrupt_id)

    # ── process diagnostics ─────────────────────────────────────────────────
    # Factory-wide and best effort: callers must never let a telemetry write
    # affect startup, run claiming, or terminal status. See diagnostics.record.

    async def append_system_event(self, kind: str, **fields: Any) -> SystemEvent:
        """Append a factory event; `fields` holds `_SystemEventFields`'s."""
        event = _SystemEventFields(**fields)
        now = utcnow()
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                """
                INSERT INTO system_events (created_at, kind, level, source, message, run_id, data)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _iso(now),
                    kind,
                    event.level,
                    event.source,
                    event.message,
                    event.run_id,
                    json.dumps(event.data or {}),
                ),
            )
            await conn.commit()
            event_id = cursor.lastrowid
        return SystemEvent(
            id=event_id,
            created_at=now,
            kind=kind,
            level=event.level,
            source=event.source,
            message=event.message,
            run_id=event.run_id,
            data=event.data or {},
        )

    async def list_system_events(
        self,
        kind: str | None = None,
        after_id: int = 0,
        limit: int = 100,
    ) -> list[SystemEvent]:
        clauses = ["id > ?"]
        params: list[Any] = [after_id]
        if kind is not None:
            clauses.append("kind = ?")
            params.append(kind)
        params.append(limit)
        rows = await self._read_all(
            f"SELECT * FROM system_events WHERE {' AND '.join(clauses)} "
            "ORDER BY id ASC LIMIT ?",
            tuple(params),
        )
        return [_system_event_from_row(row) for row in rows]

    # ── interrupts ──────────────────────────────────────────────────────────

    async def create_interrupt(
        self, run_id: str, kind: InterruptKind, title: str, **fields: Any
    ) -> Interrupt:
        """Open a decision for the human; `fields` holds `_InterruptFields`'s."""
        content = _InterruptFields(**fields)
        now = utcnow()
        interrupt = Interrupt(
            id=_new_id("int"),
            run_id=run_id,
            kind=kind,
            title=title,
            body=content.body,
            payload=content.payload or {},
            created_at=now,
        )
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute(
                """
                INSERT INTO interrupts (id, run_id, kind, title, body, payload, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    interrupt.id,
                    run_id,
                    kind.value,
                    title,
                    content.body,
                    json.dumps(interrupt.payload),
                    interrupt.status.value,
                    _iso(now),
                ),
            )
            await conn.commit()
        return interrupt

    async def get_interrupt(self, interrupt_id: str) -> Interrupt | None:
        row = await self._read_one("SELECT * FROM interrupts WHERE id = ?", (interrupt_id,))
        return _interrupt_from_row(row) if row else None

    async def list_interrupts(
        self,
        run_id: str | None = None,
        status: InterruptStatus | None = None,
    ) -> list[Interrupt]:
        clauses: list[str] = []
        params: list[Any] = []
        if run_id is not None:
            clauses.append("run_id = ?")
            params.append(run_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = await self._read_all(
            f"SELECT * FROM interrupts {where} ORDER BY created_at DESC", tuple(params)
        )
        return [_interrupt_from_row(row) for row in rows]

    async def answer_interrupt(
        self,
        run_id: str,
        interrupt_id: str,
        response: str,
        prompt: str | None = None,
    ) -> Interrupt | None:
        now = utcnow()
        async with self._write_lock, connect(self.db_path) as conn:
            cursor = await conn.execute(
                "SELECT * FROM interrupts WHERE id = ? AND run_id = ?", (interrupt_id, run_id)
            )
            row = await cursor.fetchone()
            if row is None:
                return None
            if row["status"] != InterruptStatus.PENDING.value:
                raise ValueError("interrupt is not pending")
            # The optional note rides beside the choice (escalations only —
            # the respond route enforces the kind); a database without the
            # column yet simply keeps None.
            if "prompt" in row.keys():
                await conn.execute(
                    "UPDATE interrupts SET status = ?, response = ?, prompt = ?, "
                    "answered_at = ? WHERE id = ?",
                    (
                        InterruptStatus.ANSWERED.value,
                        response,
                        prompt,
                        _iso(now),
                        interrupt_id,
                    ),
                )
            else:
                await conn.execute(
                    "UPDATE interrupts SET status = ?, response = ?, "
                    "answered_at = ? WHERE id = ?",
                    (InterruptStatus.ANSWERED.value, response, _iso(now), interrupt_id),
                )
            await conn.commit()
        await self.requeue_for_resume(run_id, interrupt_id)
        return await self.get_interrupt(interrupt_id)

    async def cancel_pending_interrupts(self, run_id: str) -> None:
        now = utcnow()
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute(
                "UPDATE interrupts SET status = ?, answered_at = ? "
                "WHERE run_id = ? AND status = ?",
                (
                    InterruptStatus.CANCELLED.value,
                    _iso(now),
                    run_id,
                    InterruptStatus.PENDING.value,
                ),
            )
            await conn.commit()

    async def escalation_cancel_eligible(self, run_id: str) -> bool:
        """True when the human cancelled this run at an escalation decision.

        The escalation interrupt is its own kind, and `Cancel` — its
        destructive option — is the only answer that ends a run as
        cancelled at escalation. No other decision kind can ever
        qualify.
        """
        rows = await self._read_all(
            "SELECT status, response FROM interrupts "
            "WHERE run_id = ? AND kind = ?",
            (run_id, InterruptKind.ESCALATION.value),
        )
        for row in rows:
            if (
                row["status"] == InterruptStatus.ANSWERED.value
                and row["response"] == GATE_CANCEL
            ):
                return True
        return False

    # ── agent settings ──────────────────────────────────────────────────
    #
    # Runtime-editable per-agent overrides (the cockpit's model picker). The
    # database — not the manifest or env — is the source so a running factory
    # can change them without a restart; the next run picks them up.

    async def get_agent_models(self, agent: str) -> list[ModelChoice]:
        """The models one agent uses, in the order they are tried."""
        rows = await self._read_all(
            "SELECT account, model FROM agent_models WHERE agent = ? ORDER BY position", (agent,)
        )
        return [ModelChoice(account=row["account"], model=row["model"]) for row in rows]

    async def set_agent_models(self, models: dict[str, list[ModelChoice]]) -> None:
        """Replace the model lists of the given agents, all or none."""
        async with self._write_lock, connect(self.db_path) as conn:
            for agent, choices in models.items():
                await conn.execute("DELETE FROM agent_models WHERE agent = ?", (agent,))
                await conn.executemany(
                    "INSERT INTO agent_models VALUES (?, ?, ?, ?)",
                    [(agent, i, choice.account, choice.model) for i, choice in enumerate(choices)],
                )
            await conn.commit()

    # ── AI accounts ─────────────────────────────────────────────────────────

    async def get_logins(self) -> dict[str, str]:
        """The connected accounts: name to the id of the current sign-in."""
        rows = await self._read_all("SELECT name, login FROM accounts")
        return {row["name"]: row["login"] for row in rows}

    async def set_login(self, name: str, login: str | None) -> None:
        """Record a new sign-in, or that the account is signed out."""
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute("DELETE FROM accounts WHERE name = ?", (name,))
            await conn.execute("DELETE FROM model_limits WHERE account = ?", (name,))
            if login:
                await conn.execute("INSERT INTO accounts (name, login) VALUES (?, ?)", (name, login))
            await conn.commit()

    async def get_usage(self, name: str) -> list[UsageWindow]:
        row = await self._read_one("SELECT usage FROM accounts WHERE name = ?", (name,))
        return [UsageWindow.model_validate(item) for item in json.loads(row["usage"])] if row else []

    async def set_usage(self, name: str, usage: list[UsageWindow]) -> None:
        body = json.dumps([window.model_dump(mode="json") for window in usage])
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute("UPDATE accounts SET usage = ? WHERE name = ?", (body, name))
            await conn.commit()

    async def set_limit(self, choice: ModelChoice, until: datetime) -> None:
        """Skip one model until its allowance is back."""
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute(
                "INSERT OR REPLACE INTO model_limits VALUES (?, ?, ?)",
                (choice.account, choice.model, _iso(until)),
            )
            await conn.commit()

    async def get_limits(self) -> dict[ModelChoice, datetime]:
        """Every model still out of allowance, and until when."""
        rows = await self._read_all("SELECT account, model, until FROM model_limits")
        limits = {
            ModelChoice(account=row["account"], model=row["model"]): datetime.fromisoformat(
                row["until"]
            )
            for row in rows
        }
        now = utcnow()
        return {choice: until for choice, until in limits.items() if until > now}

    # ── factory setup ───────────────────────────────────────────────────────
    #
    # Operator choices made in the cockpit (active runtime, repository,
    # default branch). Secrets are intentionally absent: they live only in the
    # generated `.env` file. The database is authoritative for the non-secret
    # choices so a factory restart cannot silently revert a cockpit change.

    async def get_factory_settings(self) -> dict[str, str]:
        rows = await self._read_all("SELECT key, value FROM factory_settings")
        return {row["key"]: row["value"] for row in rows}

    async def get_factory_setting(self, key: str) -> str | None:
        rows = await self._read_all(
            "SELECT value FROM factory_settings WHERE key = ?", (key,)
        )
        if not rows:
            return None
        return str(rows[0]["value"])

    async def set_factory_settings(self, values: dict[str, str]) -> None:
        if not values:
            return
        now = _iso(utcnow())
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.executemany(
                "INSERT INTO factory_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET "
                "value = excluded.value, updated_at = excluded.updated_at",
                [(key, value, now) for key, value in values.items()],
            )
            await conn.commit()

    # ── repo static checks ───────────────────────────────────────────────
    # Static checks belong to a repository. Stored explicitly (manual or
    # discovered-then-saved) so the gate runs exactly what the user configured.

    async def list_repo_checks(self, repo: str) -> list[dict[str, Any]]:
        rows = await self._read_all(
            "SELECT repo, name, command, stage, source, updated_at FROM repo_checks "
            "WHERE repo = ? ORDER BY name ASC",
            (repo,),
        )
        return [dict(row) for row in rows]

    async def get_repo_checks_setup(self, repo: str) -> str:
        """The repo's gate setup command ('' when none was configured)."""
        return (await self.get_factory_setting(f"repo_checks_setup:{repo}")) or ""

    async def set_repo_checks_setup(self, repo: str, command: str) -> None:
        await self.set_factory_settings({f"repo_checks_setup:{repo}": command.strip()})

    async def replace_repo_checks(
        self,
        repo: str,
        checks: list[dict[str, Any]],
        *,
        setup_command: str | None = None,
    ) -> list[dict[str, Any]]:
        now = _iso(utcnow())
        async with self._write_lock, connect(self.db_path) as conn:
            await conn.execute("DELETE FROM repo_checks WHERE repo = ?", (repo,))
            for item in checks:
                await conn.execute(
                    "INSERT INTO repo_checks (repo, name, command, stage, source, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        repo,
                        item["name"],
                        item["command"],
                        item.get("stage", "precommit"),
                        item.get("source", "manual"),
                        now,
                    ),
                )
            settings = {f"repo_checks_configured:{repo}": "1"}
            if setup_command is not None:
                settings[f"repo_checks_setup:{repo}"] = setup_command.strip()
            await conn.executemany(
                "INSERT INTO factory_settings (key, value, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
                [(key, value, now) for key, value in settings.items()],
            )
            await conn.commit()
        return await self.list_repo_checks(repo)
