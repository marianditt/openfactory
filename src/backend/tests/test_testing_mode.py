"""The production/test boundary: the test factory refuses to construct in a
production configuration, and production selects the real agent.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openfactory.agents import get_agent_runner
from openfactory.agents.runner import SandboxedAgent
from openfactory.config import Settings
from openfactory.models import AgentRole
from openfactory.store import Store
from openfactory.testing import FakeAgent, FakeGate, FixtureRepoProvider


def test_test_factory_requires_explicit_testing() -> None:
    # given a production configuration
    production = Settings(_env_file=None)

    # then every test-factory component refuses to construct
    with pytest.raises(RuntimeError):
        FakeAgent(production)
    with pytest.raises(RuntimeError):
        FakeGate(production)
    with pytest.raises(RuntimeError):
        FixtureRepoProvider(production)


def test_production_agent_is_sandboxed(tmp_path: Path) -> None:
    # given a production configuration
    settings = Settings(_env_file=None)

    # when the agent runner is selected
    runner = get_agent_runner(settings, store=Store(tmp_path / "db"), agent=AgentRole.TESTER)

    # then it is the sandboxed agent
    assert isinstance(runner, SandboxedAgent)
