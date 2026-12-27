"""Run one agent's rounds in the sandbox, on whichever model is available.

A round's input and output are files (the run dossier), its workspace is the
role's materialized view, and its conversation continues across rounds. When a
model's account is out of allowance the round goes on with the agent's next
model: the files changed so far stay, and the new model starts a conversation
of its own from the same brief, the role's memory, and the list of changes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..accounts import Accounts, Reading, gather, storage, write_config
from ..config import Settings
from ..harnesses import HARNESSES
from ..harnesses.base import ACCOUNT, FACTORY, SCOPE_FILE, Access, Limit
from ..layout import Layout, LayoutError, parse_layout
from ..models import ModelChoice, UsageWindow
from ..sandbox import SandboxError
from ..store import Store
from ..views import (
    READ_ONLY_ROLES,
    ViewError,
    copy_back,
    inventory,
    inventory_changes,
    project,
    role_view,
    workspace_scope,
)
from . import dossier
from .base import AgentFailure, AgentResult, AgentRole, AgentSend, EmitFn
from .protocol import parse_result
from .sessions import Session, Sessions, close_run

logger = logging.getLogger(__name__)

# A limit that ends within this time is waited out; a longer one switches.
_SHORT_WAIT = timedelta(minutes=5)


@dataclass
class _Round:
    """How one attempt at a round ended."""

    result: AgentResult
    limit: Limit | None = None


class SandboxedAgent:
    def __init__(
        self,
        settings: Settings,
        *,
        store: Store,
        agent: AgentRole,
        accounts: Accounts | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self.agent = agent
        self.accounts = accounts or Accounts(settings, store)
        self.sessions = Sessions(settings)

    async def close_run(self, run_id: str) -> None:
        await close_run(self.accounts, self.sessions, run_id)

    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult:
        # Scoped to this role before any file is written: a delegate never
        # receives a raw report, and the reviewer never receives a brief.
        request = request.for_role(self.agent)
        before = inventory(request.workspace)
        models = await self.store.get_agent_models(self.agent)
        retries = 0
        while True:
            choice, blocked = await self._choose(models)
            if choice is None:
                return blocked
            outcome = await self._attempt(choice, request, emit)
            if outcome.limit is None:
                return outcome.result
            wait = self._wait(outcome.limit, retries)
            if wait is not None:
                retries += 1
                await emit(
                    "log",
                    f"{_label(choice)} is busy; trying again in {wait:.0f}s",
                    {"stream": "system", "phase": str(self.agent), "retry": retries},
                )
                await asyncio.sleep(wait)
            else:
                retries = 0
                until = outcome.limit.resets_at or datetime.now(UTC) + timedelta(
                    seconds=self.settings.agent_limit_cooldown
                )
                await self.store.set_limit(choice, until)
                await emit(
                    "log",
                    f"{_label(choice)} has reached its usage limit until {_clock(until)}",
                    {
                        "stream": "system",
                        "phase": str(self.agent),
                        "account": choice.account,
                        "model": choice.model,
                        "until": until.isoformat(),
                    },
                )
            changes = inventory_changes(before, inventory(request.workspace))
            request = request.model_copy(
                update={"unfinished": sorted({*request.unfinished, *changes})}
            )

    async def _choose(
        self, models: list[ModelChoice]
    ) -> tuple[ModelChoice | None, AgentFailure | None]:
        """The first model that can work now, or why none can."""
        logins = await self.store.get_logins()
        usable = [choice for choice in models if choice.account in logins]
        if not usable:
            return None, self._blocked(
                f"The {self.agent} has no AI account to work with. Connect one under AI accounts, "
                "then continue."
            )
        limits = await self.store.get_limits()
        for choice in usable:
            if choice not in limits:
                return choice, None
        earliest = min(limits[choice] for choice in usable)
        names = ", ".join(_label(choice) for choice in usable)
        return None, self._blocked(
            f"The {self.agent} has used up its allowance on {names}.", retry_at=earliest
        )

    def _wait(self, limit: Limit, retries: int) -> float | None:
        """Seconds to wait before the same model, or None to switch now."""
        if retries >= self.settings.agent_rate_limit_retries:
            return None
        if limit.resets_at is None:
            return self.settings.agent_rate_limit_backoff * (retries + 1)
        remaining = limit.resets_at - datetime.now(UTC)
        return max(remaining.total_seconds(), 1) if remaining <= _SHORT_WAIT else None

    # ── one attempt ─────────────────────────────────────────────────────────

    def _layout(self, workspace: Path) -> Layout:
        """The declared layout this role's view is derived from.

        Parsing alone, because `prepare` validated the tree and the run itself
        is changing it. The read-only roles see everything whatever the
        manifest says, so one broken mid-run (a rebase conflict inside it)
        never stops the orchestrator from routing the repair. The writing
        roles' barrier *is* the manifest: without it there is no view.
        """
        try:
            return parse_layout(workspace)
        except LayoutError:
            if self.agent in READ_ONLY_ROLES:
                return Layout(apps=())
            raise

    async def _attempt(self, choice: ModelChoice, request: AgentSend, emit: EmitFn) -> _Round:
        harness = HARNESSES[choice.account]
        login = (await self.store.get_logins())[choice.account]
        run_id = request.run_id
        session = self.sessions.load(run_id, self.agent)
        if session is None or not session.continues(choice, login):
            if session is not None:
                await self.sessions.forget(self.accounts, run_id, self.agent, session)
            session = Session(
                id=str(uuid.uuid4()), account=choice.account, model=choice.model, login=login
            )
        try:
            layout = self._layout(request.workspace)
            image = await self.accounts.ensure_image(harness)
        except (LayoutError, SandboxError) as exc:
            return _Round(self._failure(str(exc)))

        role = str(self.agent)
        round_no = dossier.prepare_round(
            request.workspace, role, request, newcomer=not session.started
        )
        # The container mounts the role's materialized view, never the
        # workspace: what the view hides does not exist for the agent.
        directory = self.sessions.agent_dir(run_id, self.agent)
        view = project(request.workspace, layout, self.agent, directory / "view")
        dossier.publish_round(request.workspace, role, view.view)
        writes = self.agent not in READ_ONLY_ROLES
        # Only the bulk file tool reads the scope, and only writing roles have it.
        scope = {SCOPE_FILE: json.dumps(workspace_scope(self.agent, layout))} if writes else {}
        write_config(
            directory / "config",
            harness,
            Access(
                writes=writes,
                hidden=role_view(self.agent, layout).deny,
                memory=dossier.memory_relpath(role),
            ),
            scope,
        )
        volumes = [
            (storage(self.settings, harness), ACCOUNT),
            (str(self.settings.host_path_for(directory / "config")), f"{FACTORY}:ro"),
        ]
        if harness.session_dir:
            volumes.append(
                (
                    str(self.settings.host_path_for(self.sessions.store_dir(run_id, self.agent))),
                    f"{ACCOUNT}/{harness.session_dir}",
                )
            )
        await emit(
            "log",
            f"Round {round_no} on {_label(choice)}",
            {
                "stream": "system",
                "phase": role,
                "account": choice.account,
                "model": choice.model,
                "round": round_no,
                "inbox": dossier.inbox_relpath(role, round_no),
                "continues": session.started,
            },
        )

        reading = Reading()
        prompt = dossier.frame_prompt(role, round_no)

        async def on_line(line: str) -> None:
            event = harness.read(line)
            gather(reading, event)
            if event.usage:
                await self.store.set_usage(
                    choice.account,
                    [
                        UsageWindow(name=w.window, used=w.used, resets_at=w.resets_at)
                        for w in event.usage
                    ],
                )
            if event.text.strip():
                await emit("log", event.text.strip(), {"stream": "agent"})
            if event.error:
                await emit("error", event.error, {"stream": "agent"})

        command = harness.command(
            model=choice.model, session=session.id, resume=session.started, prompt=prompt
        )
        # Recorded before the start: a harness refuses to create a conversation
        # twice, and continues one it has barely begun.
        session.started = True
        self.sessions.save(run_id, self.agent, session)
        try:
            outcome = await self.accounts.sandbox.run(
                view.view,
                command,
                run_id=run_id,
                image=image,
                on_line=on_line,
                labels={"openfactory.role": "agent", "openfactory.agent": role},
                volumes=volumes,
                extra_env=await self.accounts.environment(harness),
            )
        except SandboxError as exc:
            result: AgentResult = self._failure(str(exc))
        else:
            if outcome.stderr.strip():
                await emit("log", outcome.stderr.strip()[-4000:], {"stream": "stderr"})
            result = await self._result(choice, outcome.returncode, outcome.stderr, reading)
        # Whatever the round wrote returns even when it failed: the next
        # attempt builds its view from the workspace and must find the work.
        dossier.collect_memory(request.workspace, role, view.view)
        try:
            copy_back(view)
        except (ViewError, OSError) as exc:
            result = self._failure(str(exc))
        dossier.write_outbox(request.workspace, role, round_no, result)
        limited = reading.limit if isinstance(result, AgentFailure) else None
        return _Round(result, limited)

    async def _result(
        self, choice: ModelChoice, returncode: int, stderr: str, reading: Reading
    ) -> AgentResult:
        text = "\n".join(reading.texts)
        failed = returncode != 0 or (reading.errors and not text)
        # Not every program names a missing login as the reason of a failure.
        if reading.signed_out or (
            failed
            and reading.limit is None
            and not await self.accounts.signed_in(HARNESSES[choice.account])
        ):
            await self.store.set_login(choice.account, None)
            label = HARNESSES[choice.account].label
            return self._blocked(
                f"{label} asks you to sign in again. Reconnect it under AI accounts, then continue."
            )
        if failed:
            detail = reading.errors[-1] if reading.errors else stderr.strip()[-4000:]
            return self._failure(detail or "the agent stopped without an answer", text)
        return parse_result(text, agent=self.agent)

    def _failure(self, error: str, text: str = "") -> AgentFailure:
        return AgentFailure(agent=self.agent, error=error[:20_000], text=text)

    def _blocked(self, error: str, retry_at: datetime | None = None) -> AgentFailure:
        return AgentFailure(status="blocked", agent=self.agent, error=error, retry_at=retry_at)


def _label(choice: ModelChoice) -> str:
    return f"{HARNESSES[choice.account].label} ({choice.model})"


def _clock(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%b %d, %H:%M} UTC"
