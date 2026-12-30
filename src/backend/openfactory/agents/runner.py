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
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ..accounts import Accounts, Reading, gather, storage, write_config
from ..config import Settings
from ..harnesses import HARNESSES
from ..harnesses.base import (
    ACCOUNT,
    BULK_TOOL,
    FACTORY,
    LAYOUT_TOOL,
    SCOPE_FILE,
    Access,
    Event,
    Harness,
    Limit,
)
from ..layout import Layout, LayoutError, parse_layout
from ..models import ModelChoice, UsageWindow
from ..sandbox import SandboxError
from ..steps import AttemptOutcome
from ..store import Store
from ..views import (
    READ_ONLY_ROLES,
    Projection,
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
from .protocol import _FENCED_JSON, SENTINEL, _decode_object, parse_result
from .sessions import Session, Sessions, close_run

logger = logging.getLogger(__name__)

# A limit that ends within this time is waited out; a longer one switches.
_SHORT_WAIT = timedelta(minutes=5)

# The one factory tool each role has; the others have none.
_TOOLS = {
    AgentRole.IMPLEMENTER: BULK_TOOL,
    AgentRole.TESTER: BULK_TOOL,
    AgentRole.ORCHESTRATOR: LAYOUT_TOOL,
}


@dataclass
class _Round:
    """How one attempt at a round ended."""

    result: AgentResult
    limit: Limit | None = None


def _ending(attempt: _Round) -> AttemptOutcome:
    if attempt.limit is not None:
        return "limit"
    if not isinstance(attempt.result, AgentFailure):
        return "ok"
    # Without a limit, only a missing sign-in blocks an attempt.
    return "signed_out" if attempt.result.status == "blocked" else "crashed"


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
        # receives a raw report, and the implementation reviewer never receives a brief.
        request = request.for_role(self.agent)
        before = inventory(request.workspace)
        models = await self.store.get_agent_models(self.agent)
        retries = 0
        while True:
            choice, blocked = await self._choose(models)
            if choice is None:
                return blocked
            self.store.steps.begin_attempt(request.run_id, choice)
            outcome = await self._attempt(choice, request, emit)
            self.store.steps.end_attempt(request.run_id, _ending(outcome))
            if outcome.limit is None:
                return outcome.result
            wait = self._wait(outcome.limit, retries)
            if wait is not None:
                retries += 1
                await emit(
                    "log",
                    f"{_label(choice)} busy; retrying in {wait:.0f}s",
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
                    f"{_label(choice)} usage limit reached until {_clock(until)}",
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
                f"The {self.agent.label} has no AI account to work with. Connect one under AI accounts, "
                "then continue."
            )
        limits = await self.store.get_limits()
        for choice in usable:
            if choice not in limits:
                return choice, None
        earliest = min(limits[choice] for choice in usable)
        names = ", ".join(_label(choice) for choice in usable)
        return None, self._blocked(
            f"The {self.agent.label} has used up its allowance on {names}.", retry_at=earliest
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
        session = await self._session(choice, request.run_id)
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
        directory = self.sessions.agent_dir(request.run_id, self.agent)
        view = project(request.workspace, layout, self.agent, directory / "view")
        dossier.publish_round(request.workspace, role, view.view)
        volumes = self._configure(harness, layout, request.run_id)
        await self._announce(emit, choice, round_no, session.started)

        reading = Reading()
        command = harness.command(
            model=choice.model,
            session=session.id,
            resume=session.started,
            prompt=dossier.frame_prompt(role, round_no),
        )
        # Recorded before the start: a harness refuses to create a conversation
        # twice, and continues one it has barely begun.
        session.started = True
        self.sessions.save(request.run_id, self.agent, session)
        try:
            outcome = await self.accounts.sandbox.run(
                view.view,
                command,
                run_id=request.run_id,
                image=image,
                on_line=self._line_handler(choice, reading, emit),
                labels={"openfactory.role": "agent", "openfactory.agent": role},
                volumes=volumes,
                extra_env=await self.accounts.environment(harness),
            )
        except SandboxError as exc:
            result: AgentResult = self._failure(str(exc))
        else:
            await _log_stderr(emit, outcome.stderr)
            result = await self._result(choice, outcome.returncode, outcome.stderr, reading)
        result = self._collect(request.workspace, view, result)
        dossier.write_outbox(request.workspace, role, round_no, result)
        limited = reading.limit if isinstance(result, AgentFailure) else None
        return _Round(result, limited)

    async def _session(self, choice: ModelChoice, run_id: str) -> Session:
        """The role's conversation, or a new one when it cannot be continued."""
        login = (await self.store.get_logins())[choice.account]
        session = self.sessions.load(run_id, self.agent)
        if session is not None:
            if session.continues(choice, login):
                return session
            await self.sessions.forget(self.accounts, run_id, self.agent, session)
        return Session(
            id=str(uuid.uuid4()), account=choice.account, model=choice.model, login=login
        )

    def _configure(
        self, harness: Harness, layout: Layout, run_id: str
    ) -> list[tuple[object, str]]:
        """Write the round's configuration; the volumes its container mounts."""
        directory = self.sessions.agent_dir(run_id, self.agent)
        writes = self.agent not in READ_ONLY_ROLES
        # Only the bulk file tool reads the scope, and only writing roles have it.
        scope = {SCOPE_FILE: json.dumps(workspace_scope(self.agent, layout))} if writes else {}
        write_config(
            directory / "config",
            harness,
            Access(
                writes=writes,
                hidden=role_view(self.agent, layout).deny,
                memory=dossier.memory_relpath(str(self.agent)),
                tool=_TOOLS.get(self.agent),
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
        return volumes

    async def _announce(
        self, emit: EmitFn, choice: ModelChoice, round_no: int, continues: bool
    ) -> None:
        role = str(self.agent)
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
                "continues": continues,
            },
        )

    def _line_handler(
        self, choice: ModelChoice, reading: Reading, emit: EmitFn
    ) -> Callable[[str], Awaitable[None]]:
        """What happens to each line of the harness's output."""
        harness = HARNESSES[choice.account]

        async def on_line(line: str) -> None:
            event = harness.read(line)
            gather(reading, event)
            if event.usage:
                await self._record_usage(choice.account, event.usage)
            await _log_event(emit, event)

        return on_line

    async def _record_usage(self, account: str, usage) -> None:
        windows = [UsageWindow(name=w.window, used=w.used, resets_at=w.resets_at) for w in usage]
        await self.store.set_usage(account, windows)

    def _collect(self, workspace: Path, view: Projection, result: AgentResult) -> AgentResult:
        """Bring the round's work back; the result, or why that failed."""
        # Whatever the round wrote returns even when it failed: the next
        # attempt builds its view from the workspace and must find the work.
        dossier.collect_memory(workspace, str(self.agent), view.view)
        try:
            copy_back(view)
        except (ViewError, OSError) as exc:
            return self._failure(str(exc))
        return result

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


async def _log_stderr(emit: EmitFn, stderr: str) -> None:
    if stderr.strip():
        await emit("log", stderr.strip()[-4000:], {"stream": "stderr", "kind": "output"})


async def _log_event(emit: EmitFn, event: Event) -> None:
    """Put what one line of output says into the run log."""
    if event.thinking.strip():
        await emit("log", event.thinking.strip(), {"stream": "agent", "kind": "thinking"})
    text = _without_result_line(event.text)
    if text:
        await emit("log", text, {"stream": "agent"})
    for tool in event.tools:
        arguments = _clipped(tool.input)
        await emit(
            "log",
            _tool_message(tool.name, arguments),
            {"stream": "agent", "kind": "tool", "tool": tool.name, "input": arguments},
        )
    if event.error:
        await emit("error", event.error, {"stream": "agent"})


def _without_result_line(text: str) -> str:
    """The agent's prose without its result payload, wherever that sits.

    The factory reports the payload's content through its own events, so
    keeping it in the log would say the same thing twice.
    """
    spans = sorted(_result_spans(text))
    if not spans:
        return text.strip()
    pieces, done = [], 0
    for start, end in [*spans, (len(text), len(text))]:
        piece = re.sub(r"\A(?:[ \t]*\n)+|\s+\Z", "", text[done:start])
        if piece:
            pieces.append(piece)
        done = max(done, end)
    return "\n".join(pieces).strip()


def _result_spans(text: str) -> list[tuple[int, int]]:
    """Where the payloads are, in the forms `protocol._extract_json` accepts."""
    spans = [
        found.span()
        for found in _FENCED_JSON.finditer(text)
        if _has_status(found.group(1), repair=False)
    ]
    last = text.rfind(SENTINEL)
    done = 0
    for found in re.finditer(re.escape(SENTINEL), text):
        index, after = found.span()
        start = text.find("{", after)
        if index < done or start == -1 or -1 < text.find(SENTINEL, after) < start:
            continue
        # Only the last prefix may introduce a truncated object, as in the parser.
        length = _payload_length(text[start:].rstrip(), repair=index == last)
        # A later prefix inside the object is the one the parser would read.
        if length is None or index < last < start + length:
            continue
        done = start + length
        spans += _payload_spans(text, index, start, done)
    return spans


def _has_status(body: str, *, repair: bool) -> bool:
    value = _decode_object(body, repair=repair)
    return value is not None and "status" in value


def _payload_length(body: str, *, repair: bool) -> int | None:
    """How much of `body`, which starts at a `{`, the payload takes."""
    if _has_status(body, repair=False):
        return json.JSONDecoder().raw_decode(body)[1]
    if not repair:
        return None
    ends = [position + 1 for position, char in enumerate(body) if char == "}"][-4:]
    for end in reversed(ends):
        if _has_status(body[:end], repair=True):
            return end
    return len(body) if _has_status(body, repair=True) else None


def _payload_spans(text: str, index: int, start: int, end: int) -> list[tuple[int, int]]:
    """The prefix at `index` and its object, with the code marks around them."""
    before, after = text[:index], text[end:]
    gap = text[index + len(SENTINEL) : start]
    if not re.fullmatch(r"[\s`]*(?:```json\s*)?", gap):
        # Words between the prefix and the object are prose and stay.
        return [(index, index + len(SENTINEL)), (start, end)]
    opening, closing = (
        _fence_marks(before, gap, after) or _tick_marks(before, gap, after) or (index, 0)
    )
    return [(opening, end + closing)]


def _fence_marks(before: str, gap: str, after: str) -> tuple[int, int] | None:
    """Where a code fence around the payload starts, and how far past it ends."""
    closing = re.match(r"\s*```", after)
    if not closing:
        return None
    opening = re.search(r"```(?:json)?[ \t]*\n\s*\Z", before)
    if opening and before.count("```") % 2:
        return opening.start(), closing.end()
    return (len(before), closing.end()) if "```" in gap else None


def _tick_marks(before: str, gap: str, after: str) -> tuple[int, int] | None:
    """The same for inline backticks."""
    tick = re.search(r"`+[ \t]*\Z", before)
    closing = re.match(r"[ \t]*`+", after)
    if closing and (tick or "`" in gap):
        return (tick.start() if tick else len(before)), closing.end()
    return None


def _clipped(arguments: object) -> dict:
    """A tool call's arguments, short enough to store with an event."""
    if not isinstance(arguments, dict):
        return {}
    clipped = {}
    for key, value in arguments.items():
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        clipped[str(key)] = text[:2000] + "…" if len(text) > 2000 else value
    return clipped


def _tool_message(name: str, arguments: dict) -> str:
    """One line naming the tool and what it works on."""
    for key in ("file_path", "filePath", "path", "pattern", "command"):
        target = arguments.get(key)
        if isinstance(target, str) and target:
            return f"{name}: {target.removeprefix('/workspace/')}"[:200]
    return name


def _label(choice: ModelChoice) -> str:
    return f"{HARNESSES[choice.account].label} ({choice.model})"


def _clock(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%b %d, %H:%M} UTC"
