"""Run one agent's rounds in the sandbox, on whichever model is available.

A round's input is files (the run dossier), its output is the message it hands
in through a tool (`tools`), its workspace is the role's materialized view, and
its conversation continues across rounds. When a model's account is out of allowance the round goes on with the agent's next
model: the files changed so far stay, and the new model starts a conversation
of its own from the same task, the role's memory, and the list of changes.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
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
    OUT,
    TOOLS_FILE,
    Access,
    Event,
    Harness,
    Limit,
)
from ..layout import Layout, LayoutError, parse_layout
from ..messages import InvalidMessage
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
from .base import (
    AgentFailure,
    AgentResult,
    AgentRole,
    AgentSend,
    EmitFn,
    Violation,
    not_valid,
    refused,
)
from .sessions import Session, Sessions, close_run
from .tools import MESSAGE_TOOLS, complete

logger = logging.getLogger(__name__)

# A limit that ends within this time is waited out; a longer one switches.
_SHORT_WAIT = timedelta(minutes=5)

# The factory tools a role has beside those that hand in its messages.
_WORK_TOOLS = {
    AgentRole.IMPLEMENTER: (BULK_TOOL,),
    AgentRole.TESTER: (BULK_TOOL,),
    AgentRole.ORCHESTRATOR: (LAYOUT_TOOL,),
}
_NOTHING_SENT = (
    "nothing was handed in: end the round by calling one of your tools for it; "
    "what you only write as an answer is lost"
)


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
    if attempt.result.status == "invalid":
        return "invalid_result"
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
        # receives a raw report, and the implementation reviewer never receives a task.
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
            request.workspace, role, request, newcomer=not session.id
        )
        # The container mounts the role's materialized view, never the
        # workspace: what the view hides does not exist for the agent.
        directory = self.sessions.agent_dir(request.run_id, self.agent)
        view = project(request.workspace, layout, self.agent, directory / "view")
        history = self.store.steps.seen_by(request.run_id, self.agent.phase)
        dossier.publish_round(request.workspace, role, view.view, history)
        volumes = self._configure(harness, layout, request.run_id)
        out = self._empty_out(request.run_id)
        volumes.append((str(self.settings.host_path_for(out)), OUT))
        await self._announce(emit, choice, round_no, bool(session.id))

        reading = Reading()
        command = harness.command(
            model=choice.model,
            session=session.id,
            prompt=dossier.frame_prompt(
                role, round_no, [harness.tool_name(tool.name) for tool in MESSAGE_TOOLS[self.agent]]
            ),
        )
        try:
            outcome = await self.accounts.sandbox.run(
                view.view,
                command,
                run_id=request.run_id,
                image=image,
                on_line=self._line_handler(request.run_id, session, reading, emit),
                labels={"openfactory.role": "agent", "openfactory.agent": role},
                volumes=volumes,
                extra_env=await self.accounts.environment(harness),
            )
        except SandboxError as exc:
            result: AgentResult = self._failure(str(exc))
        else:
            await _log_stderr(emit, outcome.stderr)
            result = self._handed_in(out, request) or await self._why_not(
                choice, outcome.returncode, outcome.stderr, reading
            )
        result = self._collect(request, view, result)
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
        return Session(account=choice.account, model=choice.model, login=login)

    def _configure(
        self, harness: Harness, layout: Layout, run_id: str
    ) -> list[tuple[object, str]]:
        """Write the round's configuration; the volumes its container mounts."""
        directory = self.sessions.agent_dir(run_id, self.agent)
        writes = self.agent not in READ_ONLY_ROLES
        work_tools = _WORK_TOOLS.get(self.agent, ())
        message_tools = MESSAGE_TOOLS[self.agent]
        tools = {
            BULK_TOOL: workspace_scope(self.agent, layout) if BULK_TOOL in work_tools else None,
            LAYOUT_TOOL: LAYOUT_TOOL in work_tools,
            "messages": [
                {"name": tool.name, "description": tool.description, "schema": tool.schema()}
                for tool in message_tools
            ],
            "out": OUT,
        }
        write_config(
            directory / "config",
            harness,
            Access(
                writes=writes,
                hidden=role_view(self.agent, layout).deny,
                memory=dossier.memory_relpath(str(self.agent)),
                tools=(*work_tools, *(tool.name for tool in message_tools)),
            ),
            {TOOLS_FILE: json.dumps(tools)},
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

    def _empty_out(self, run_id: str) -> Path:
        """Where this attempt's message will lie, writable for the sandbox user."""
        out = self.sessions.agent_dir(run_id, self.agent) / "out"
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        if os.geteuid() == 0:
            os.chown(out, self.settings.sandbox_uid, self.settings.sandbox_gid)
        return out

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
        self, run_id: str, session: Session, reading: Reading, emit: EmitFn
    ) -> Callable[[str], Awaitable[None]]:
        """What happens to each line of the harness's output."""
        harness = HARNESSES[session.account]

        async def on_line(line: str) -> None:
            event = harness.read(line)
            gather(reading, event)
            if event.session and event.session != session.id:
                # Saved at once, so that an interrupted round can be continued.
                session.id = event.session
                self.sessions.save(run_id, self.agent, session)
            if event.usage:
                await self._record_usage(session.account, event.usage)
            await _log_event(emit, event)

        return on_line

    async def _record_usage(self, account: str, usage) -> None:
        windows = [UsageWindow(name=w.window, used=w.used, resets_at=w.resets_at) for w in usage]
        await self.store.set_usage(account, windows)

    def _collect(self, request: AgentSend, view: Projection, result: AgentResult) -> AgentResult:
        """Bring the round's work back; the result, or why that failed."""
        # Whatever the round wrote returns even when it failed: the next
        # attempt builds its view from the workspace and must find the work.
        memory = dossier.collect_memory(request.workspace, str(self.agent), view.view)
        self.store.steps.remember(request.run_id, memory)
        try:
            outside = copy_back(view)
        except (ViewError, OSError) as exc:
            return self._failure(str(exc))
        failed = isinstance(result, AgentFailure) and result.status != "invalid"
        if not outside or failed:
            return result
        earlier = result.violations if isinstance(result, AgentFailure) else []
        return refused(self.agent, [*earlier, *(self._outside(path) for path in outside)])

    def _outside(self, path: str) -> Violation:
        why = (
            "your role changes no files"
            if self.agent in READ_ONLY_ROLES
            else "this file is outside your view"
        )
        message = f"{path}: {why}, so your change was not kept. Do your work without it."
        return Violation(rule="outside_view", file=path, message=message)

    def _handed_in(self, out: Path, request: AgentSend) -> AgentResult | None:
        """The message the agent sent, whatever became of its program afterwards."""
        file = out / "message.json"
        if file.is_symlink() or not file.is_file():
            return None
        try:
            match json.loads(file.read_text(encoding="utf-8")):
                case {"tool": str(name), "message": dict(given)}:
                    return complete(self.agent, name, given, request)
        except InvalidMessage as exc:
            return not_valid(self.agent, exc)
        except ValueError:
            pass  # the tool did not write this file
        return refused(self.agent, [Violation(message=_NOTHING_SENT)])

    async def _why_not(
        self, choice: ModelChoice, returncode: int, stderr: str, reading: Reading
    ) -> AgentFailure:
        """Why the program ended without a message."""
        failed = returncode != 0 or (reading.errors and not reading.texts)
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
            return self._failure(detail or "the agent stopped without an answer")
        return refused(self.agent, [Violation(message=_NOTHING_SENT)])

    def _failure(self, error: str) -> AgentFailure:
        return AgentFailure(agent=self.agent, error=error[:20_000])

    def _blocked(self, error: str, retry_at: datetime | None = None) -> AgentFailure:
        return AgentFailure(status="blocked", agent=self.agent, error=error, retry_at=retry_at)


async def _log_stderr(emit: EmitFn, stderr: str) -> None:
    if stderr.strip():
        await emit("log", stderr.strip()[-4000:], {"stream": "stderr", "kind": "output"})


async def _log_event(emit: EmitFn, event: Event) -> None:
    """Put what one line of output says into the run log."""
    if event.thinking.strip():
        await emit("log", event.thinking.strip(), {"stream": "agent", "kind": "thinking"})
    if event.text.strip():
        await emit("log", event.text.strip(), {"stream": "agent"})
    for tool in event.tools:
        arguments = _clipped(tool.input)
        await emit(
            "log",
            _tool_message(tool.name, arguments),
            {"stream": "agent", "kind": "tool", "tool": tool.name, "input": arguments},
        )
    if event.error:
        await emit("error", event.error, {"stream": "agent"})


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
