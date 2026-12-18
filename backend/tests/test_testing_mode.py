"""The production/test boundary: the test factory refuses to construct in a
production configuration, and production selects the real OpenCode agent.
"""

from __future__ import annotations

import pytest

from openfactory.agents import OpenCodeAgent, get_agent_runner
from openfactory.config import Settings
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


def test_production_agent_is_opencode() -> None:
    # given a production configuration
    settings = Settings(_env_file=None)

    # when the agent runner is selected
    runner = get_agent_runner(settings)

    # then it is the sandboxed OpenCode agent
    assert isinstance(runner, OpenCodeAgent)
