"""Test factory components.

Production code never imports this package, except behind an explicit
``Settings.testing`` guard. The deterministic agent, gate, and fixture
repository exist only so unit, component, integration, acceptance, and
end-to-end suites can exercise the same graph and API without Docker,
network, or real credentials.
"""

from __future__ import annotations

from ..config import Settings
from .agents import (
    FakeAgent,
    FakeOrchestratorAgent,
    FakePlannerAgent,
    FakeReviewerAgent,
    FakeTesterAgent,
    malformed_result,
)
from .gate import FakeGate
from .repos import FixtureRepoProvider
from .trackers import FakeIssueTracker

__all__ = [
    "FakeAgent",
    "FakeOrchestratorAgent",
    "FakeGate",
    "FakeIssueTracker",
    "FakePlannerAgent",
    "FakeReviewerAgent",
    "FakeTesterAgent",
    "FixtureRepoProvider",
    "malformed_result",
    "install_test_factory",
]


def install_test_factory(settings: Settings) -> None:
    """Register test-only providers on an explicitly test-mode process.

    This is what makes ``OPENFACTORY_TESTING=1`` usable for local acceptance
    runs. It refuses to run in a production configuration.
    """
    if not settings.testing:
        raise RuntimeError("the test factory requires Settings(testing=True)")

    from ..connectors.issues import register_issue_tracker
    from ..connectors.repos import register_repo_provider

    register_repo_provider("fixture", FixtureRepoProvider)
    register_issue_tracker("fake", FakeIssueTracker)
