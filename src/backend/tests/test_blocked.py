"""A run without a usable AI account waits in the inbox and goes on later."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.agents.base import AgentFailure, AgentRole
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.issues import register_issue_tracker
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.models import InterruptStatus, RunCreate, RunStatus, RunWorkflow
from openfactory.store import Store
from openfactory.testing import (
    FakeAgent,
    FakeImplementationReviewerAgent,
    FakeIssueTracker,
    FakeOrchestratorAgent,
    FakePlannerAgent,
    FakePlanReviewerAgent,
    FakeTesterAgent,
    FixtureRepoProvider,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
RETRY_AT = datetime(2030, 1, 1, tzinfo=UTC)
FAKES = {
    AgentRole.IMPLEMENTER: FakeAgent,
    AgentRole.ORCHESTRATOR: FakeOrchestratorAgent,
    AgentRole.TESTER: FakeTesterAgent,
    AgentRole.IMPLEMENTATION_REVIEWER: FakeImplementationReviewerAgent,
    AgentRole.PLANNER: FakePlannerAgent,
    AgentRole.PLAN_REVIEWER: FakePlanReviewerAgent,
}
PLAN_ROLES = (AgentRole.PLANNER, AgentRole.PLAN_REVIEWER)

register_repo_provider("fixture", FixtureRepoProvider)
register_issue_tracker("fake", FakeIssueTracker)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    settings = Settings(
        _env_file=None,
        state_dir=tmp_path / "state",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        repo_connector="fixture",
        issue_tracker="fake",
        pr_review=False,
        testing=True,
    )
    settings.ensure_dirs()
    return settings


def blocked_once(role: AgentRole, settings: Settings, partial: dict[str, str] | None = None):
    """The role's fake, whose first round runs out of allowance halfway."""

    class Blocked(FAKES[role]):
        waited = False
        unfinished: list[str] | None = None

        async def send(self, *, request, emit):
            if self.waited:
                self.unfinished = request.unfinished
                return await super().send(request=request, emit=emit)
            self.waited = True
            for rel, content in (partial or {}).items():
                (request.workspace / rel).write_text(content, encoding="utf-8")
            return AgentFailure(
                status="blocked", agent=role, error="Out of allowance.", retry_at=RETRY_AT
            )

    return build(Blocked, role, settings)


def build(fake: type, role: AgentRole, settings: Settings):
    """A fake that asks no questions; the plan reviewer's takes no `ask`."""
    if role is AgentRole.PLAN_REVIEWER:
        return fake(settings)
    return fake(settings, ask=False)


async def start(settings: Settings, role: AgentRole, agent, checkpointer):
    store = Store(settings.db_path)
    await store.init()
    agents = {name: build(fake, name, settings) for name, fake in FAKES.items()} | {role: agent}
    runner = GraphRunner(
        settings,
        store,
        EventRecorder(store, EventBus()),
        agents.pop(AgentRole.IMPLEMENTER),
        checkpointer,
        **{str(name): fake for name, fake in agents.items()},
    )
    workflow = RunWorkflow.PLAN if role in PLAN_ROLES else RunWorkflow.IMPLEMENT
    run = await store.create_run(RunCreate(task="Add a report", workflow=workflow))
    return store, runner, run


async def proceed(store: Store, runner: GraphRunner, run_id: str):
    """Execute until the next pause; return the pending decision, if any."""
    await runner.execute(await store.claim_next())
    pending = await store.list_interrupts(run_id, InterruptStatus.PENDING)
    return pending[0] if pending else None


@pytest.mark.parametrize("role", list(AgentRole))
async def test_every_agent_waits_and_repeats_its_round(settings: Settings, role: AgentRole) -> None:
    agent = blocked_once(role, settings)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        store, runner, run = await start(settings, role, agent, checkpointer)
        waiting = await proceed(store, runner, run.id)
        assert waiting is not None
        assert waiting.kind.value == "blocked"
        assert waiting.body == "Out of allowance."
        assert waiting.payload["agent"] == role
        assert datetime.fromisoformat(waiting.payload["retry_at"]) == RETRY_AT
        assert waiting.payload["choices"] == ["Continue", "Cancel"]

        await store.answer_interrupt(run.id, waiting.id, "Continue")
        following = await proceed(store, runner, run.id)
        if role in PLAN_ROLES:
            assert following.kind.value == "plan_confirm"
            return
        assert following is None
        assert (await store.get_run(run.id)).status is RunStatus.SUCCEEDED
        state = await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        assert not state.values.get("attempts")
        assert state.values["blocked"] is None


async def test_the_wait_can_be_cancelled(settings: Settings) -> None:
    role = AgentRole.IMPLEMENTER
    agent = blocked_once(role, settings)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        store, runner, run = await start(settings, role, agent, checkpointer)
        waiting = await proceed(store, runner, run.id)
        await store.answer_interrupt(run.id, waiting.id, "Cancel")
        assert await proceed(store, runner, run.id) is None
        assert (await store.get_run(run.id)).status is RunStatus.CANCELLED


async def test_work_from_before_the_wait_is_reviewed_and_still_checked(settings: Settings) -> None:
    """A round is one round, however often it waited.

    A file the implementer must not touch, changed before the wait, would
    otherwise count as the starting point of the repeated round.
    """
    role = AgentRole.IMPLEMENTER
    agent = blocked_once(role, settings, {"tests/planted.py": "x", "src/demo/half.py": "y"})
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        store, runner, run = await start(settings, role, agent, checkpointer)
        waiting = await proceed(store, runner, run.id)
        await store.answer_interrupt(run.id, waiting.id, "Continue")
        following = await proceed(store, runner, run.id)
        assert agent.unfinished == ["src/demo/half.py", "tests/planted.py"]
        assert following.kind.value == "escalation"
        assert following.payload["origin"] == "view_violation"
        assert "tests/planted.py" in (following.body or "")
