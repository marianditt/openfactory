"""Agent runners: the real OpenCode agent and its result protocol.

The deterministic test agent lives in ``openfactory.testing`` and is never
exported from production code.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import (
    AgentHandle,
    AgentResult,
    AgentRunner,
    ConflictReport,
    EmitFn,
    get_agent_runner,
)

if TYPE_CHECKING:
    from .opencode import OpenCodeAgent

__all__ = [
    "AgentHandle",
    "AgentResult",
    "AgentRunner",
    "ConflictReport",
    "EmitFn",
    "OpenCodeAgent",
    "get_agent_runner",
]


def __getattr__(name: str) -> object:
    # Import lazily: `opencode.bundle` imports AgentResult from this package, so
    # eagerly importing the OpenCode agent here would create a circular import.
    if name == "OpenCodeAgent":
        from .opencode import OpenCodeAgent

        return OpenCodeAgent
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
