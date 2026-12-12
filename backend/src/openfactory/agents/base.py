"""Agent runner interface and result protocol."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..config import Settings

EmitFn = Callable[..., Awaitable[None]]


@dataclass
class AgentResult:
    status: str = "done"  # plan | question | done | error
    text: str = ""
    plan: str | None = None
    question: str | None = None
    summary: str | None = None
    changed_files: list[str] = field(default_factory=list)
    error: str | None = None


class AgentRunner(Protocol):
    async def plan(
        self,
        *,
        task: str,
        workspace: Path,
        repo_context: str,
        emit,
        run_id: str = "",
    ) -> AgentResult: ...

    async def implement(
        self,
        *,
        task: str,
        plan: str | None,
        answer: str | None,
        workspace: Path,
        repo_context: str,
        emit,
        run_id: str = "",
    ) -> AgentResult: ...


def get_agent_runner(settings: Settings) -> AgentRunner:
    # Production always runs the sandboxed OpenCode agent. The deterministic
    # test agent lives in ``openfactory.testing`` and is only reachable when a
    # test explicitly enables the test factory.
    if settings.testing:
        from ..testing import FakeAgent

        return FakeAgent(settings)

    from .opencode import OpenCodeAgent

    return OpenCodeAgent(settings)
