"""Agent runners: the fake deterministic agent and the real OpenCode agent."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import AgentResult, AgentRunner, EmitFn, get_agent_runner
from .fake import FakeAgent

if TYPE_CHECKING:
    from .opencode import OpenCodeAgent

__all__ = ["AgentResult", "AgentRunner", "EmitFn", "FakeAgent", "OpenCodeAgent", "get_agent_runner"]


def __getattr__(name: str) -> object:
    # Import lazily: `opencode.bundle` imports AgentResult from this package, so
    # eagerly importing the OpenCode agent here would create a circular import.
    if name == "OpenCodeAgent":
        from .opencode import OpenCodeAgent

        return OpenCodeAgent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
