"""Agent runners: the fake deterministic agent and the real OpenCode agent."""

from .base import AgentResult, AgentRunner, EmitFn, get_agent_runner
from .fake import FakeAgent
from .opencode import OpenCodeAgent

__all__ = ["AgentResult", "AgentRunner", "EmitFn", "FakeAgent", "OpenCodeAgent", "get_agent_runner"]
