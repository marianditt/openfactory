"""A run without a usable AI account waits in the inbox and goes on later."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from support import graph_runner, new_store, pending_interrupts, register_fakes

from openfactory.agents.base import AgentFailure, AgentRole
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.models import RunCreate, RunStatus, RunWorkflow
from openfactory.store import Store
from openfactory.testing import (
    FakeAgent,
    FakeImplementationReviewerAgent,
    FakeOrchestratorAgent,
    FakePlannerAgent,
    FakePlanReviewerAgent,
    FakeTesterAgent,
)
from openfactory.testing.agents import answer_in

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

register_fakes()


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
    store = await new_store(settings)
    agents = {name: build(fake, name, settings) for name, fake in FAKES.items()} | {role: agent}
    runner = graph_runner(
        settings,
        store,
        checkpointer,
        agents.pop(AgentRole.IMPLEMENTER),
        **{str(name): fake for name, fake in agents.items()},
    )
    workflow = RunWorkflow.PLAN if role in PLAN_ROLES else RunWorkflow.IMPLEMENT
    run = await store.create_run(RunCreate(task="Add a report", workflow=workflow))
    return store, runner, run


def _note_who_hears(agent, role: AgentRole, remark: str, heard: list[AgentRole]) -> None:
    """Add the role to `heard` for each round whose request carries the remark."""
    send = agent.send

    async def noting(*, request, emit):
        if answer_in(request.for_role(role)) == remark:
            heard.append(role)
        return await send(request=request, emit=emit)

    agent.send = noting


async def proceed(store: Store, runner: GraphRunner, run_id: str):
    """Execute until the next pause; return the pending decision, if any."""
    await runner.execute(await store.claim_next())
    pending = await pending_interrupts(store, run_id)
    return pending[0] if pending else None


@pytest.mark.parametrize("role", list(AgentRole))
async def test_every_agent_waits_and_repeats_its_round(settings: Settings, role: AgentRole) -> None:
    agent = blocked_once(role, settings)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        store, runner, run = await start(settings, role, agent, checkpointer)
        waiting = await proceed(store, runner, run.id)
        assert waiting is not None
        assert waiting.kind.value == "blocked"
        assert waiting.body.endswith("Out of allowance.")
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


@pytest.mark.parametrize("role", list(AgentRole))
async def test_a_remark_waits_for_the_next_agent_that_decides(
    settings: Settings, role: AgentRole
) -> None:
    """The tester and the implementer hear it through the orchestrator only."""
    agent = blocked_once(role, settings)
    delegate = role in (AgentRole.TESTER, AgentRole.IMPLEMENTER)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        store, runner, run = await start(settings, role, agent, checkpointer)
        waiting = await proceed(store, runner, run.id)
        heard: list[AgentRole] = []
        for name in (AgentRole.ORCHESTRATOR, AgentRole.TESTER, AgentRole.IMPLEMENTER, role):
            runs_it = runner.agent if name is AgentRole.IMPLEMENTER else getattr(runner, name)
            _note_who_hears(runs_it, name, "Mind the names.", heard)

        await store.answer_interrupt(run.id, waiting.id, "Continue", prompt="Mind the names.")
        await proceed(store, runner, run.id)

        assert set(heard) == {AgentRole.ORCHESTRATOR if delegate else role}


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
