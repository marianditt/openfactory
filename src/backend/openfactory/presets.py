"""The quality levels a user can choose instead of picking models.

This is the one place that names models by default. Each list is an order of
preference; a level uses the entries whose account is connected and answers.
"""

from __future__ import annotations

from .agents.base import AgentRole
from .models import ModelChoice, Quality

_FREE = ModelChoice(account="opencode", model="opencode/big-pickle")
_GO_FAST = ModelChoice(account="opencode", model="opencode-go/deepseek-v4.1-flash")
_GO_STRONG = ModelChoice(account="opencode", model="opencode-go/kimi-k3.1-pro")
_HAIKU = ModelChoice(account="claude-code", model="haiku")
_SONNET = ModelChoice(account="claude-code", model="sonnet")
_OPUS = ModelChoice(account="claude-code", model="opus")

# Routing work: planning with the user, and deciding who does what next.
_ROUTING = (AgentRole.PLANNER, AgentRole.ORCHESTRATOR)
_BUILDING = (AgentRole.IMPLEMENTER, AgentRole.TESTER)

# Per level, the preferences for routing, building, and reviewing.
_LEVELS: dict[Quality, tuple[list[ModelChoice], list[ModelChoice], list[ModelChoice]]] = {
    "economical": (
        [_FREE, _GO_FAST, _HAIKU],
        [_FREE, _GO_FAST, _SONNET],
        [_FREE, _GO_STRONG, _SONNET],
    ),
    "balanced": (
        [_FREE, _GO_FAST, _HAIKU],
        [_GO_STRONG, _SONNET, _FREE],
        [_OPUS, _GO_STRONG, _FREE],
    ),
    "best": (
        [_SONNET, _GO_STRONG, _FREE],
        [_OPUS, _GO_STRONG, _FREE],
        [_OPUS, _GO_STRONG, _FREE],
    ),
}


def preset(level: Quality) -> dict[AgentRole, list[ModelChoice]]:
    """Every agent's order of preference at one quality level."""
    routing, building, reviewing = _LEVELS[level]
    return {
        role: routing if role in _ROUTING else building if role in _BUILDING else reviewing
        for role in AgentRole
    }
