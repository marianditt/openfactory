import asyncio
import subprocess
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.agents.base import AgentResult
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.github import PullRequest
from openfactory.connectors.repos import (
    GitError,
    RebaseResult,
    register_repo_provider,
)
from openfactory.events import EventBus, EventRecorder
from openfactory.models import (
    CheckSpec,
    InterruptKind,
    InterruptStatus,
    RunCreate,
    RunStatus,
)
from openfactory.store import Store
from openfactory.testing import (
    FakeAgent,
    FakeDrafterAgent,
    FakeGate,
    FakeReviewerAgent,
    FakeTesterAgent,
    FixtureRepoProvider,
)
from openfactory.testing.agents import DEFAULT_FAKE_PLAN

REPO_ROOT = Path(__file__).resolve().parents[3]


register_repo_provider("fixture", FixtureRepoProvider)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        mirrors_dir=tmp_path / "mirrors",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        repo_connector="fixture",
        testing=True,
    )


def _gate_events(events, phase: str) -> list:
    return [
        event
        for event in events
        if event.type == "phase.started" and event.data.get("phase") == phase
    ]


def _git(*args: str, cwd: Path) -> str:
    """Real git in a workspace, the way a landed upstream move would run it."""
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _step(step):
    """A scripted rebase step: a plain result, or a callable workspace → result."""
    return step if callable(step) else (lambda workspace: step)


class ScriptedRebaseProvider(FixtureRepoProvider):
    """A fixture provider whose gate rebases are scripted and recorded.

    `rebases` / `continues` are consumed one per call — each entry is a
    `RebaseResult` or a callable receiving the workspace (which may raise, to
    model a failed fetch, or run real git, to model a landed move). An
    exhausted script answers like any provider without an upstream. Every
    call is recorded into `order`, which the gate shares, so tests can assert
    the fetch/rebase/resolution/check ordering.
    """

    name = "scripted"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.rebases: list = []
        self.continues: list = []
        self.order: list[str] = []
        self.saw: dict[str, str] = {}

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        self.order.append("rebase")
        if not self.rebases:
            return await super().rebase(workspace, repo_ref)
        return _step(self.rebases.pop(0))(workspace)

    async def continue_rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        self.order.append("continue")
        if not self.continues:
            return await super().continue_rebase(workspace, repo_ref)
        return _step(self.continues.pop(0))(workspace)


class GhostLayoutProvider(FixtureRepoProvider):
    """A fixture workspace whose manifest declares an app that does not exist.

    The stock demo fixture conforms to its own `openfactory.yaml`; this
    provider swaps in one that names `src/ghost`, so a run through it must
    fail the layout gate at `prepare` — before any agent sees the tree.
    """

    name = "ghost-layout"

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        base_sha = await super().prepare(workspace, repo_ref)
        (workspace / "openfactory.yaml").write_text(
            "apiVersion: openfactory/v1\n"
            "apps:\n"
            "  ghost:\n"
            "    path: src/ghost\n"
            "    tests:\n"
            "      - tests/**\n",
            encoding="utf-8",
        )
        return base_sha


register_repo_provider("ghost-layout", GhostLayoutProvider)


class PRFixtureProvider(FixtureRepoProvider):
    """A fixture repository that publishes PR #4 and merges it.

    The stock fixture cannot publish; this one stands in for a PR-capable
    connector so a run through it walks the whole publication leg — the
    agent review, the publish, the merge — with the human PR review
    disabled, the same auto-approve a merged deployment would take.
    """

    name = "pr-fixture"
    supports_pull_requests = True

    async def publish(
        self, workspace: Path, *, repo_ref: str | None, title: str, body: str
    ) -> PullRequest | None:
        return PullRequest(number=4, url="https://example.test/pull/4", state="open")

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str
    ) -> str:
        assert number == 4
        return "merged-sha"


register_repo_provider("pr-fixture", PRFixtureProvider)


class RecordingGate(FakeGate):
    """The deterministic gate, recording every run into the provider's order.

    `fail_stages` scopes the failing rounds to one stage (the FakeGate's own
    `fail_times` bound applies to every stage, which would also fail rounds a
    test did not ask for).
    """

    def __init__(
        self,
        settings: Settings,
        order: list[str],
        *,
        fail_times: int = 0,
        fail_stages: dict[str, int] | None = None,
    ) -> None:
        super().__init__(settings, fail_times=fail_times)
        self.order = order
        self.fail_stages = fail_stages or {}

    async def run(self, workspace: Path, checks, *, run_id: str, emit, setup_command: str = ""):
        stage = checks[0].stage if checks else "precommit"
        self.order.append(f"gate:{stage}")
        saved, self.fail_times = self.fail_times, self.fail_stages.get(
            stage, self.fail_times
        )
        try:
            return await super().run(
                workspace,
                checks,
                run_id=run_id,
                emit=emit,
                setup_command=setup_command,
            )
        finally:
            self.fail_times = saved


def _scripted(settings: Settings) -> ScriptedRebaseProvider:
    """One scripted provider instance wired in as the run's repo connector."""
    provider = ScriptedRebaseProvider(settings)
    register_repo_provider("scripted", lambda _settings: provider)
    settings.repo_connector = "scripted"
    return provider


async def _drive(settings: Settings, store: Store, agent, gate) -> str:
    """Run one task through the graph to a terminal state; return the run id."""
    recorder = EventRecorder(store, EventBus())
    async with AsyncSqliteSaver.from_conn_string(
        str(settings.checkpoints_db)
    ) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="Add a scripted helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        return run.id


def _conflict_step(workspace: Path) -> RebaseResult:
    """A stopped rebase: both sides of the conflict sit in the workspace files."""
    (workspace / "README.md").write_text(
        "The demo repository.\n"
        "<<<<<<< HEAD\n"
        "The agent's line.\n"
        "=======\n"
        "The upstream line.\n"
        ">>>>>>> origin/main\n",
        encoding="utf-8",
    )
    return RebaseResult(
        status="conflict",
        base_branch="main",
        conflicts=["README.md"],
        output="the rebase onto origin/main stopped with conflicts; resolve the marked files",
    )


_UNRESOLVED = RebaseResult(
    status="conflict",
    base_branch="main",
    conflicts=["README.md"],
    output="these files still carry a whole conflict hunk; finish the resolution",
)


async def test_fake_run_pauses_then_completes(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    bus = EventBus()
    recorder = EventRecorder(store, bus)
    agent = FakeAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)

        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].body
        assert pending[0].kind.value == "clarify"
        # The clarify payload routes the answer: who asked, and which node
        # the answer returns to.
        assert pending[0].payload["agent"] == "implementer"
        assert pending[0].payload["return_to"] == "code"

        # The checkpoint carries the routing across the pause: which role's
        # session asked, and its handle under that role's key. The drafter
        # already finished, so the plan it drafted rides the checkpoint too.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question"] == "Should I add a unit test for the new module?"
        assert values["question_agent"] == "implementer"
        assert values["implementation_plan"]["goal"] == "Add a report module to the demo app"
        keyed = values["agent_handles"]["implementer"]
        assert keyed["session_id"] == f"ses_fake_{run.id}"
        assert keyed["agent"] == "implementer"
        assert values["agent_handle"] == keyed

        await store.answer_interrupt(run.id, pending[0].id, "Yes, add a test")

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert finished.commit_sha
        assert finished.summary

        # The answer returned to the asking role's session: the same fake
        # session took the task, asked, and took the answer — and the
        # routing is spent once the round completes.
        assert agent.opened == [run.id, run.id]
        assert agent.sent_answers == [None, "Yes, add a test"]
        assert agent.closed == [run.id]
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] is None

        workspace = settings.workspaces_dir / run.id
        diff, files = await FixtureRepoProvider(settings).diff(workspace)
        assert "factory_report.py" in diff
        # The tester's falsifying test rides the same single commit as the
        # implementer's source: it was written before any implementation
        # existed, and the fixture's own test sits untouched beside it.
        assert "tests/test_factory_report.py" in files
        assert (workspace / "tests" / "test_greeting.py").read_text(
            encoding="utf-8"
        ) == (
            "from demo.greeting import greet\n"
            "\n"
            "\n"
            "def test_greet() -> None:\n"
            '    assert greet("factory") == "Hello, factory!"\n'
        )
        assert "OpenFactory" in (
            workspace / "tests" / "test_factory_report.py"
        ).read_text(encoding="utf-8")

        events = await store.list_events(run.id)
        types = [event.type for event in events]
        assert "phase.started" in types
        assert "interrupt.created" in types
        assert "artifact.updated" in types
        phases = {event.data.get("phase") for event in events if event.type == "phase.started"}
        assert {
            "prepare", "draft", "tester", "clarify", "code", "commit", "rebase", "checks",
            "tests", "done",
        } <= phases


async def test_the_drafted_plan_reaches_the_code_prompt(settings: Settings) -> None:
    """A fake-driven run walks draft → tester → code with the plan injected.

    The drafter drafts the plan from the task; the validated plan rides the
    checkpointed state into the implementer's prompt, while the task beside
    it stays exactly what the human typed. The tester's round between them
    carries the same plan — it is the relay's middle leg.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(settings)
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The drafter drafted once, from the task; the implementer then got
        # the same task with the whole validated plan beside it.
        assert drafter.sent_tasks == ["Add a health check endpoint"]
        assert agent.sent_tasks == ["Add a health check endpoint"]
        assert agent.sent_plans[0] == {**DEFAULT_FAKE_PLAN, "pseudo_code": None}
        assert agent.sent_answers == [None]

        # The run walked the relay in order: prepare, draft, tester, code.
        events = await store.list_events(run.id)
        order = [
            event.data.get("phase")
            for event in events
            if event.type == "phase.started"
        ]
        assert order[:4] == ["prepare", "draft", "tester", "code"]


async def test_the_implementer_never_sees_a_test_path(settings: Settings) -> None:
    """The information barrier, end to end on a fake-driven run.

    The fixture declares `tests/**` and carries a test file; the run's own
    tester adds its falsifying test at the same declared path. The
    implementer's rounds — first round, and every listing after — carry
    the blind context: no test path appears in it, not even the one the
    run's tester wrote, while the drafter's round keeps the full one.
    The gates still run and pass, and both test files sit in the
    workspace, exactly as their authors left them.
    """
    settings.static_check_command = "make lint"  # the gates really run
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The drafter read the full repository: its listing names the
        # fixture's test file.
        assert len(drafter.sent_contexts) == 1
        assert "tests/test_greeting.py" in drafter.sent_contexts[0]

        # No round of the implementer's ever names a test path — not the
        # fixture's, not the run's own tester's. (The README is an
        # ordinary file in its view and may mention the tests directory in
        # prose — the barrier hides test paths, not the repo's own
        # documentation.)
        assert agent.sent_contexts
        for context in agent.sent_contexts:
            assert "tests/test_greeting.py" not in context
            assert "test_greeting" not in context
            assert "test_factory_report" not in context
        # The source it works on is all there.
        assert "src/demo/greeting.py" in agent.sent_contexts[0]
        assert "README.md" in agent.sent_contexts[0]

        # The gates ran and passed, with both authors' tests intact: the
        # fixture's file untouched, the run's tester's file beside it.
        assert gate.calls.get("precommit") == 1
        workspace = settings.workspaces_dir / run.id
        assert (workspace / "tests" / "test_greeting.py").read_text(
            encoding="utf-8"
        ) == (
            "from demo.greeting import greet\n"
            "\n"
            "\n"
            "def test_greet() -> None:\n"
            '    assert greet("factory") == "Hello, factory!"\n'
        )
        assert sorted(path.name for path in (workspace / "tests").iterdir()) == [
            "test_factory_report.py",
            "test_greeting.py",
        ]


async def test_the_tester_writes_tests_before_any_implementation(
    settings: Settings,
) -> None:
    """The relay's testing round, end to end on a fake-driven run.

    The tester runs after the drafter and before the implementer, works
    from the drafter's plan alone, and writes its tests at a path the
    manifest declares — before any implementation exists to test. The
    test it writes falsifies a buggy implementation: it asserts the
    plan's acceptance criterion, so code that does not meet the plan
    fails against it.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter, tester=tester
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The relay in order: the plan is drafted, the tests are written
        # from it, and only then does the implementer code.
        events = await store.list_events(run.id)
        order = [
            event.data.get("phase")
            for event in events
            if event.type == "phase.started"
        ]
        assert order[:4] == ["prepare", "draft", "tester", "code"]

        # The tester's one round carried the drafter's validated plan, and
        # no implementation existed yet when it wrote the tests.
        assert tester.sent_plans == [{**DEFAULT_FAKE_PLAN, "pseudo_code": None}]
        assert tester.saw_source == [False]

        # The tests sit at the manifest's declared path and assert the
        # plan's acceptance criterion.
        test = settings.workspaces_dir / run.id / "tests" / "test_factory_report.py"
        assert "OpenFactory" in test.read_text(encoding="utf-8")


async def test_the_tester_never_sees_a_source_path(settings: Settings) -> None:
    """The tester's side of the information barrier, end to end.

    Its frozen context is the manifest's declared test paths alone: the
    fixture's test file is named in it, the scaffolded directory where
    new tests may be created rides alongside, and no source path, no
    README, and not the manifest that names the bounds ever crosses
    into the tester's session.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    tester = FakeTesterAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, tester=tester
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        assert len(tester.sent_contexts) == 1
        context = tester.sent_contexts[0]
        # The declared test paths, and the scaffold to create new ones in.
        assert "tests/test_greeting.py" in context
        assert "- tests" in context
        # Nothing else: no source, no README, not the manifest.
        assert "src/demo" not in context
        assert "README.md" not in context
        assert "openfactory.yaml" not in context


async def test_the_tester_changes_ride_the_single_commit(settings: Settings) -> None:
    """One commit carries the tester's tests and the implementer's code.

    The tests are workspace changes like any other: written before any
    implementation exists, committed with it, and never split off into a
    commit of their own.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="One commit for both"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

    finished = await store.get_run(run.id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    workspace = settings.workspaces_dir / run.id
    assert _git("rev-list", "--count", f"{finished.base_sha}..HEAD", cwd=workspace) == "1"
    _, files = await FixtureRepoProvider(settings).diff(workspace)
    assert "tests/test_factory_report.py" in files
    assert "src/demo/factory_report.py" in files


async def test_tester_question_round_returns_to_the_tester(settings: Settings) -> None:
    """A tester question resumes the tester's own session at `tester`.

    The question pauses through the shared clarify tagged with its
    routing — the tester asked, the answer returns to `tester` — and the
    resumed round delivers the answer to the tester's session alone: no
    other agent receives the question or its answer, and the tests are
    written only once the tester is satisfied.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    tester = FakeTesterAgent(settings, ask=True)
    agent = FakeAgent(settings, ask=False)
    answer = "Import it through the public package path"

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, tester=tester
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].kind.value == "clarify"
        assert pending[0].payload["agent"] == "tester"
        assert pending[0].payload["return_to"] == "tester"

        # The checkpoint carries the routing across the pause: the tester
        # asked, and no tests exist yet.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] == "tester"
        assert values["agent_handles"]["tester"]["agent"] == "tester"
        workspace = settings.workspaces_dir / run.id
        assert not (workspace / "tests" / "test_factory_report.py").exists()

        await store.answer_interrupt(run.id, pending[0].id, answer)

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The answer returned to the asking role's session: the same fake
        # tester session asked, then took the answer and wrote the tests.
        assert tester.opened == [run.id, run.id]
        assert tester.sent_answers == [None, answer]
        assert (workspace / "tests" / "test_factory_report.py").exists()
        # The implementer never saw the tester's Q&A: its single round
        # carried the plan, not the answer.
        assert agent.sent_answers == [None]


async def test_tester_changes_outside_the_declared_globs_fail_the_run(
    settings: Settings,
) -> None:
    """The declared test globs bound what the tester may change.

    A done round that reports a path no declared glob names fails the
    run loudly — naming the path and the declared globs — before any
    code round runs.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    rogue = FakeTesterAgent(settings, changed_files=["src/demo/rogue.py"])
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, tester=rogue
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        failed = await store.get_run(run.id)
        assert failed is not None
        assert failed.status is RunStatus.FAILED
        assert "src/demo/rogue.py" in (failed.error or "")
        assert "tests/**" in (failed.error or "")

        # The failure belongs to the testing phase: no code round ran, and
        # no interrupt was left open.
        events = await store.list_events(run.id)
        phases = {
            event.data.get("phase") for event in events if event.type == "phase.started"
        }
        assert phases == {"prepare", "draft", "tester"}
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        assert agent.opened == []


async def test_drafter_question_round_returns_to_draft(settings: Settings) -> None:
    """A drafter question resumes the drafter's own session at `draft`.

    The question pauses through clarify tagged with its routing — the
    drafter asked, the answer returns to `draft` — and the resumed round
    delivers the answer to the drafter's session alone: no other agent
    receives the question or its answer, and the plan exists only once the
    drafter is satisfied.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(settings, ask=True)
    agent = FakeAgent(settings, ask=False)
    answer = "Cover it; the fixture's demo module is the target"

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].kind.value == "clarify"
        assert pending[0].payload["agent"] == "drafter"
        assert pending[0].payload["return_to"] == "draft"

        # The checkpoint carries the routing across the pause: the drafter
        # asked, and no plan exists yet.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] == "drafter"
        assert values["implementation_plan"] is None
        assert values["agent_handles"]["drafter"]["agent"] == "drafter"

        await store.answer_interrupt(run.id, pending[0].id, answer)

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The answer returned to the asking role's own session: the same
        # fake drafter session asked, then took the answer and drafted.
        assert drafter.opened == [run.id, run.id]
        assert drafter.sent_answers == [None, answer]
        # The implementer never saw the drafter's Q&A: its single round
        # carried the plan, not the answer.
        assert agent.sent_answers == [None]
        assert agent.sent_plans[0]["goal"] == "Add a report module to the demo app"

        # The routing is spent and the plan is checkpointed once the
        # drafting round completes.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] is None
        assert values["implementation_plan"]["goal"] == "Add a report module to the demo app"


async def test_an_unshaped_drafter_plan_fails_the_run(settings: Settings) -> None:
    """The result protocol is a contract: a plan without its shape — here,
    no steps and no acceptance criteria — fails the run loudly at `draft`,
    before any code round, instead of silently implementing against a plan
    with holes in it."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(
        settings,
        plan={
            "goal": "Add a report module",
            "interfaces": [],
            "acceptance_criteria": [],
            "steps": [],
            "known_bugs": [],
        },
    )
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        failed = await store.get_run(run.id)
        assert failed is not None
        assert failed.status is RunStatus.FAILED
        assert "no usable implementation plan" in (failed.error or "")

        # The failure belongs to the drafting phase: no code round ran, no
        # interrupt was left open, and nothing reached the implementer.
        events = await store.list_events(run.id)
        phases = {
            event.data.get("phase") for event in events if event.type == "phase.started"
        }
        assert phases == {"prepare", "draft"}
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        assert agent.opened == []
        assert agent.sent_plans == []


async def test_prepare_enforces_the_layout_contract(settings: Settings) -> None:
    """The root `apps:` registry gates the run at `prepare`.

    A workspace whose manifest declares an app that does not exist fails
    there — the error naming the app, its path, and its test globs, before
    any agent sees the tree — while the stock fixture, which declares its
    own layout and conforms, proceeds past the gate into the agent phase.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        # The broken workspace: its manifest names an app that is not there.
        settings.repo_connector = "ghost-layout"
        broken_runner = GraphRunner(
            settings, store, recorder, FakeAgent(settings), checkpointer
        )
        broken = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await broken_runner.execute(claimed)

        failed = await store.get_run(broken.id)
        assert failed is not None
        assert failed.status is RunStatus.FAILED
        assert "'ghost'" in (failed.error or "")
        assert "src/ghost" in (failed.error or "")
        assert "'tests/**'" in (failed.error or "")
        events = await store.list_events(broken.id)
        phases = {
            event.data.get("phase") for event in events if event.type == "phase.started"
        }
        assert phases == {"prepare"}
        assert await store.list_interrupts(broken.id, InterruptStatus.PENDING) == []

        # The stock fixture declares its layout and conforms: the same task,
        # through the same gate, proceeds to the agent's question.
        settings.repo_connector = "fixture"
        conforming_runner = GraphRunner(
            settings, store, recorder, FakeAgent(settings), checkpointer
        )
        conforming = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        assert claimed.id == conforming.id
        await conforming_runner.execute(claimed)

        paused = await store.get_run(conforming.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        events = await store.list_events(conforming.id)
        phases = {
            event.data.get("phase") for event in events if event.type == "phase.started"
        }
        assert {"prepare", "code"} <= phases
        resolved = [
            event
            for event in events
            if event.type == "log" and event.data.get("apps") is not None
        ]
        assert resolved
        assert resolved[0].data["apps"] == [
            {"name": "demo", "path": "src/demo", "tests": ["tests/**"]}
        ]


async def test_checks_failure_feeds_report_back_to_the_drafter(
    settings: Settings,
) -> None:
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 2  # authorize one relay round before escalating
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    drafter = FakeDrafterAgent(settings)
    tester = FakeTesterAgent(settings)
    gate = FakeGate(settings, fail_times=1)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            drafter=drafter,
            tester=tester,
            gate=gate,
        )
        run = await store.create_run(RunCreate(task="Add a lint-clean helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The failing report went back to the drafter's own session as its
        # relay section — sanitized to the implementer's view: the failure
        # class survives, the raw gate output never reaches any session.
        # The implementer never receives a fix prompt on this path.
        assert agent.sent_reports == [None, None]
        sections = [section for section in drafter.sent_feedback if section is not None]
        assert len(sections) == 1
        assert 'Check "static" failed.' in sections[0]
        assert "fake failure #1" not in sections[0]
        assert "No source finding survived the filter." in sections[0]
        # The full report stayed with the human-facing event stream.
        events = await store.list_events(run.id)
        published = [
            event
            for event in events
            if event.type == "phase.finished"
            and event.data.get("phase") == "checks"
            and event.data.get("passed") is False
        ]
        assert published
        assert "fake failure #1" in published[0].data["report"]
        # The failed gate looped back through drafter → tester → code,
        # reattaching each role's own session.
        assert drafter.opened == [run.id, run.id]
        assert tester.opened == [run.id, run.id]
        assert agent.opened == [run.id, run.id]
        assert agent.closed == [run.id]
        order = [
            event.data["phase"]
            for event in events
            if event.type == "phase.started"
        ]
        assert order[:7] == [
            "prepare", "draft", "tester", "code", "commit", "rebase", "checks",
        ]
        assert order[7:10] == ["draft", "tester", "code"]

        assert len(_gate_events(events, "checks")) == 2
        failed = [
            event
            for event in events
            if event.type == "phase.finished"
            and event.data.get("phase") == "checks"
            and event.data.get("passed") is False
        ]
        assert failed
        assert failed[0].data["failed"] == ["static"]


async def test_fix_rounds_amend_the_single_run_commit(settings: Settings) -> None:
    """A fix round amends the run commit instead of stacking another one."""
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="Amend, don't stack"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

    finished = await store.get_run(run.id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    workspace = settings.workspaces_dir / run.id
    assert _git("rev-list", "--count", f"{finished.base_sha}..HEAD", cwd=workspace) == "1"
    commits = [
        event
        for event in await store.list_events(run.id)
        if event.type == "phase.finished" and event.data.get("phase") == "commit"
    ]
    assert [event.data["amend"] for event in commits] == [False, True]


async def test_checks_test_stage_relays_before_publish(settings: Settings) -> None:
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.escalation_threshold = 2  # authorize one relay round before escalating
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    drafter = FakeDrafterAgent(settings)
    gate = FakeGate(settings, fail_times=1)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add a tested helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # One failed test round, one drafter-led relay, then a passing test.
        assert len(_gate_events(await store.list_events(run.id), "tests")) == 2
        # The reduced report reached the drafter's section; the implementer
        # got no fix prompt — the raw gate output never crosses the barrier.
        assert agent.sent_reports == [None, None]
        sections = [section for section in drafter.sent_feedback if section is not None]
        assert len(sections) == 1
        assert 'Check "tests" failed.' in sections[0]
        assert "No source finding survived the filter." in sections[0]
        assert "fake failure #1" not in sections[0]


async def test_checks_exhaustion_escalates_then_cancel_cancels(settings: Settings) -> None:
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add something unfixable"))
        claimed = await store.claim_next()
        assert claimed is not None

        # One failed gate round (threshold 1) pauses for a decision.
        await runner.execute(claimed)
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        assert pending[0].payload["choices"] == ["Continue", "Cancel"]
        # The destructive choice is marked in the payload; the cockpit styles
        # exactly these as danger buttons instead of guessing from the label.
        assert pending[0].payload["destructive"] == ["Cancel"]
        assert "fake failure" in (pending[0].body or "")
        assert "checks" in (pending[0].body or "")

        # Continue gives the same agent another authorized round.
        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        # Still failing after the fresh round: ask again, then cancel.
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        cancelled_run = await store.get_run(run.id)
        assert cancelled_run is not None
        assert cancelled_run.status is RunStatus.CANCELLED
        assert cancelled_run.error == "cancelled by user"
        # The cancel path closes the session and leaves no pending decision.
        assert agent.closed == [run.id]
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_three_unresolved_gate_failures_reach_the_default_threshold(
    settings: Settings,
) -> None:
    """The unset threshold is 3: two failures authorize relays, the third asks.

    The default is what production runs with, so it is pinned here: a single
    failing gate round must not escalate — only a third unresolved failure
    pauses the run for a Continue/Cancel decision.
    """
    settings.static_check_command = "make lint"
    # escalation_threshold stays unset — the default is the value under test.
    assert settings.escalation_threshold == 3
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    drafter = FakeDrafterAgent(settings)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter, gate=gate
        )
        run = await store.create_run(RunCreate(task="Outlast the relay rounds"))
        claimed = await store.claim_next()
        assert claimed is not None

        await runner.execute(claimed)

        # The third unresolved failure is what pauses the run for a decision.
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        assert "3 time(s)" in (pending[0].body or "")
        # The gate ran three failing rounds; only the first two reports went
        # back to the drafter as authorized relay rounds.
        assert gate.calls["precommit"] == 3
        # Both relays reached the drafter sanitized — the failure class
        # alone; the raw gate output, with its per-round numbering, stays
        # with the human-facing decision instead. The implementer got no
        # fix prompt.
        assert agent.sent_reports == [None, None, None]
        sections = [section for section in drafter.sent_feedback if section is not None]
        assert len(sections) == 2
        for section in sections:
            assert 'Check "static" failed.' in section
            assert "No source finding survived the filter." in section
        assert "fake failure" not in "\n".join(sections)


async def test_continue_resets_the_gate_failure_count(settings: Settings) -> None:
    """Continue grants a fresh batch of failed rounds before asking again."""
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=3)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="Retry after a decision"))
        claimed = await store.claim_next()
        assert claimed is not None

        # Two failures reach the threshold and pause for the human.
        await runner.execute(claimed)
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]

        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        # The third failure is the first of a fresh batch: no second pause.
        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_cancelled_escalation_can_resume_verification(settings: Settings) -> None:
    """A run cancelled at escalation can be resumed to rebase+recheck only.

    The human cancelled during escalation; later they resume verification.
    The run must rebase and run checks/tests again, then pass and publish
    without returning to code and without resetting the failure count.
    """
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)  # fail once -> escalate

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="Add cancel then resume"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].kind is InterruptKind.GRAPH_DECISION

        # User chooses Cancel at escalation.
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert await store.escalation_cancel_eligible(run.id) is True

        # Manual resume verification: no code round, just rebase/checks/tests.
        gate.fail_times = 0
        opens_before = len(agent.opened)
        await store.requeue_for_verification(run.id)
        queued = await store.claim_next()
        assert queued is not None
        assert queued.resume_verify is True
        await runner.execute(queued)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        # No new code/fix round was sent (no agent session opened for code).
        assert len(agent.opened) == opens_before
        events = await store.list_events(run.id)
        types = [e.type for e in events]
        assert "run.resumed_verification" in types


async def test_resume_verification_failure_escalates_immediately(settings: Settings) -> None:
    """A gate failure after verification resume escalates directly (no count reset)."""
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="resume then fail"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        assert (await store.get_run(run.id)).status is RunStatus.CANCELLED

        opens_before = len(agent.opened)
        await store.requeue_for_verification(run.id)
        queued = await store.claim_next()
        assert queued is not None
        await runner.execute(queued)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        # No code prompt; escalated directly.
        assert len(agent.opened) == opens_before
        pending2 = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending2) == 1
        assert pending2[0].kind is InterruptKind.GRAPH_DECISION

async def test_escalation_free_text_is_not_an_action(settings: Settings) -> None:
    """Only the defined 'Cancel' choice cancels a run — never prose.

    Free text is reserved for agents, so an unrecognized answer takes the
    non-destructive branch (continue) and the human is asked again.
    """
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add something unfixable"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]

        # Prose that used to read as "give up" must keep the run alive.
        await store.answer_interrupt(run.id, pending[0].id, "abort, this is hopeless")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        still_paused = await store.get_run(run.id)
        assert still_paused is not None
        assert still_paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]

        # The exact choice is the only way to cancel the run.
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        cancelled_run = await store.get_run(run.id)
        assert cancelled_run is not None
        assert cancelled_run.status is RunStatus.CANCELLED


async def test_gate_escalation_continue_synthesizes_the_drafter_relay(
    settings: Settings,
) -> None:
    """Continue at a gate escalation re-runs the drafter-led relay, briefed.

    The gate's loop is the drafter's to close, so the Continue round
    carries a synthesized drafter section — the report already reduced to
    the implementer's view, never the raw gate output — and it rides the
    relay's own scoping: no fix prompt is sent, and the failed-round count
    restarts from zero, so the next pause needs a full fresh batch of
    failures.
    """
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    drafter = FakeDrafterAgent(settings)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, drafter=drafter, gate=gate
        )
        run = await store.create_run(RunCreate(task="Outlast one decision"))
        claimed = await store.claim_next()
        assert claimed is not None

        # Two failures reach the threshold and pause for the human.
        await runner.execute(claimed)
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        # The decision names its origin beside the stage it always carried.
        assert pending[0].payload["origin"] == "checks"
        assert pending[0].payload["stage"] == "precommit"
        assert "fake failure" in (pending[0].body or "")

        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        # No fix prompt ever reaches the implementer: every gate failure
        # is briefed into the drafter's relay section, including the
        # synthesized Continue section carrying the sanitized report.
        assert agent.sent_reports == [None, None, None, None]
        sections = [section for section in drafter.sent_feedback if section is not None]
        assert len(sections) == 3
        assert "fake failure" not in "\n".join(sections)
        assert sections[1] == (
            "The human chose Continue at the checks escalation, after "
            "the gate failed 2 time(s). Revise the plan so the "
            "gate can pass in this round.\n\n"
            'Check "static" failed.\nNo source finding survived the filter.'
        )
        assert 'Check "static" failed.' in sections[0]
        assert 'Check "static" failed.' in sections[2]
        # The count restarted: the second pause arrived only after a full
        # fresh batch of failures, not on the very next one.
        assert gate.calls["precommit"] == 4
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        assert pending[0].payload["origin"] == "checks"
        assert "fake failure" in (pending[0].body or "")

        # The run can leave the loop the same way it always could.
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert await store.escalation_cancel_eligible(run.id) is True


async def test_reviewer_escalation_continue_reuses_the_rejection_relay(
    settings: Settings,
) -> None:
    """Continue at a reviewer escalation re-runs the verdict's own relay.

    The rejection's sections are the failure feedback and their static
    selection is what Continue re-runs — the implementer's own section,
    untouched, never a synthesized gate brief. The decision's phase events
    land under the agent review the rejections came from, and the relay
    spends the feedback once before the reviewer judges again.
    """
    settings.escalation_threshold = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(
        settings,
        script=[
            {"approved": False},  # below the threshold: the relay re-runs
            {"approved": False},  # at the threshold: the human decides
            {"approved": True},  # the Continue round passes the judgment
        ],
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, reviewer=reviewer
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        # The origin is the reviewer, and no gate stage rides along — the
        # cockpit maps a stage to a gate, and this decision is not one.
        assert pending[0].payload["origin"] == "reviewer"
        assert "stage" not in pending[0].payload
        # The question carries the rejections' own feedback sections.
        assert "rejected the change 2 time(s)" in (pending[0].body or "")
        assert "relay (implementer)" in (pending[0].body or "")
        assert "Cover the report module's error behavior" in (pending[0].body or "")

        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        # The Continue round took the reviewer's own implementer section —
        # one relay round below the threshold, one after the Continue —
        # never a synthesized gate brief.
        assert [
            section for section in agent.sent_feedback if section is not None
        ] == [
            "Cover the report module's error behavior in the change.",
            "Cover the report module's error behavior in the change.",
        ]
        # The decision's phase events land under the agent review the
        # rejections came from, never a gate's phase, and name the origin.
        events = await store.list_events(run.id)
        decisions = [
            event for event in events if event.message == "Waiting for a decision"
        ]
        assert decisions
        assert all(
            event.data.get("phase") == "agent_review"
            and event.data.get("origin") == "reviewer"
            for event in decisions
        )
        continued = [
            event
            for event in events
            if event.message == "Continuing after repeated failures"
        ]
        assert continued
        assert all(event.data.get("decision") == "Continue" for event in continued)


async def test_reviewer_escalation_cancel_cancels_the_run(settings: Settings) -> None:
    """Cancel at a reviewer escalation ends the run like a gate's does.

    The same destructive choice, the same session sweep, the same
    cancelled-at-escalation record — whatever the loop that reached the
    threshold, the run keeps its Resume-verifications option.
    """
    settings.escalation_threshold = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(settings, script=[{"approved": False}])

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, reviewer=reviewer
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        assert pending[0].payload["origin"] == "reviewer"

        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert cancelled.error == "cancelled by user"
        assert agent.closed == [run.id]
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        # The Resume-verifications option survives a reviewer origin too.
        assert await store.escalation_cancel_eligible(run.id) is True


async def test_verification_resume_reviewer_rejection_escalates_immediately(
    settings: Settings,
) -> None:
    """A reviewer rejection after verification resume escalates directly.

    The resume re-runs verification only — rebase, both gates, the
    judgment — with the failed-round count kept, so a rejection that
    arrives without any agent round is the run's next failed round past
    the threshold: it lands on the reviewer's own escalation at once.
    """
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)  # fail once -> escalate
    reviewer = FakeReviewerAgent(settings, script=[{"approved": False}])

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate, reviewer=reviewer
        )
        run = await store.create_run(RunCreate(task="Resume past a rejection"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        # The gate failed once (threshold 1): pause, then cancel.
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        assert pending[0].payload["origin"] == "checks"
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        assert (await store.get_run(run.id)).status is RunStatus.CANCELLED

        # The base may have been fixed since: the gates pass now, but the
        # kept count means the reviewer's rejection is past the threshold
        # — and no agent round runs before the decision.
        gate.fail_times = 0
        opens_before = len(agent.opened)
        await store.requeue_for_verification(run.id)
        queued = await store.claim_next()
        assert queued is not None
        assert queued.resume_verify is True
        await runner.execute(queued)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        assert len(agent.opened) == opens_before
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        # The new decision names the loop that failed this time.
        assert pending[0].payload["origin"] == "reviewer"
        assert "stage" not in pending[0].payload


async def test_one_rejection_below_the_threshold_never_asks(settings: Settings) -> None:
    """A single rejection below the threshold relays without the human.

    The reviewer's rejection counts as a failed round, but the threshold
    is what bounds the loop: below it the relay re-runs at once and no
    decision interrupt is ever created.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(settings, script=[{"approved": False}])

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, reviewer=reviewer
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

    finished = await store.get_run(run.id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert all(
        item.kind is not InterruptKind.GRAPH_DECISION
        for item in await store.list_interrupts(run.id)
    )


async def test_failed_run_closes_the_session(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class ExplodingAgent(FakeAgent):
        async def send(self, *args, **kwargs):
            return AgentResult(status="error", error="the model exploded")

    agent = ExplodingAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Do something impossible"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        failed_run = await store.get_run(run.id)
        assert failed_run is not None
        assert failed_run.status is RunStatus.FAILED
        # The runner closes the session when the graph raises.
        assert agent.closed == [run.id]


async def test_cancel_requested_before_execution_stops_before_prepare(
    settings: Settings,
) -> None:
    """A run claimed with a pending cancel never reaches the agent."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Never start coding"))
        claimed = await store.claim_next()
        assert claimed is not None

        requested = await store.request_cancel(run.id)
        assert requested is not None
        assert requested.cancel_requested is True

        await runner.execute(claimed)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert cancelled.error == "cancelled by user"
        assert cancelled.cancel_requested is False
        # The entry check stopped the run before any send, and the session was
        # still closed on the cancel path.
        assert agent.sent_reports == []
        assert agent.closed == [run.id]


async def test_cancel_interrupts_a_run_stuck_inside_a_node(settings: Settings) -> None:
    """The endless-loop case: a node that never returns must still be stoppable.

    Nodes check cancellation only on entry, so the runner races the graph
    against a cancellation watcher and interrupts it mid-node.
    """
    settings.cancel_poll_seconds = 0.05
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class StuckAgent(FakeAgent):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings, ask=False)
            self.in_send = asyncio.Event()

        async def send(self, *args, **kwargs):
            self.in_send.set()
            await asyncio.sleep(3600)  # the endless loop

    agent = StuckAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Loop forever"))
        claimed = await store.claim_next()
        assert claimed is not None

        executing = asyncio.create_task(runner.execute(claimed))
        await asyncio.wait_for(agent.in_send.wait(), timeout=15)
        requested = await store.request_cancel(run.id)
        assert requested is not None
        assert requested.status is RunStatus.RUNNING

        await asyncio.wait_for(executing, timeout=15)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert cancelled.error == "cancelled by user"
        # The stuck send never finished, but the session was still closed.
        assert agent.closed == [run.id]
        # The sweep followed: whatever instance the run opened, opened but
        # never checkpointed, is gone with the run.
        assert agent.closed_runs == [run.id]
        messages = [event.message for event in await store.list_events(run.id)]
        assert "Cancellation requested; stopping the run." in messages


async def test_cancel_wins_over_a_pending_question(settings: Settings) -> None:
    """A cancel asked while the agent was mid-node must not leave a question open."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class SlowQuestionAgent(FakeAgent):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings, ask=True)
            self.in_send = asyncio.Event()

        async def send(self, *args, **kwargs):
            self.in_send.set()
            await asyncio.sleep(0.2)
            return await super().send(*args, **kwargs)

    agent = SlowQuestionAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Ask me something first"))
        claimed = await store.claim_next()
        assert claimed is not None

        executing = asyncio.create_task(runner.execute(claimed))
        await asyncio.wait_for(agent.in_send.wait(), timeout=15)
        await store.request_cancel(run.id)

        await asyncio.wait_for(executing, timeout=15)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        # The graph reached its question, but the run is cancelled instead of
        # parked in needs_input with a pending interrupt.
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        assert agent.closed == [run.id]
        assert agent.closed_runs == [run.id]


# ── the gate's rebase onto the latest selected base ─────────────────────────


async def test_empty_gate_stage_skips_rebase_and_checks(settings: Settings) -> None:
    """A stage with no configured checks is skipped without running git/gate work."""

    settings.static_check_command = None
    settings.checks = []
    settings.checks_auto = False
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    # No checks configured => no rebase, no gate execution.
    assert provider.order == []


async def test_rebase_runs_before_both_gates_on_every_round(
    settings: Settings,
) -> None:
    """Fetch/rebase once per round, then run checks and tests in order.

    The single post-commit move lands before `GateRunner.run` on every round,
    including fix rounds: both gates judge the same rebased commit, and no
    check ever runs while a move is unfinished.
    """
    settings.static_check_command = "make lint"
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.escalation_threshold = 3  # authorize both failed gate rounds
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(
        settings, provider.order, fail_stages={"precommit": 1, "prepush": 1}
    )

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    # The fixture provider has no upstream, so every move is a no-op — but the
    # ordering is the contract: one rebase per round precedes both gates, fix
    # rounds included.
    assert provider.order == [
        "rebase",
        "gate:precommit",  # fails; the report goes back into the session
        "rebase",
        "gate:precommit",  # the fix round, moved onto the fresh tip first
        "gate:prepush",  # fails; the fix re-amends and re-rebases
        "rebase",
        "gate:precommit",  # a fix after tests re-runs the earlier gate too
        "gate:prepush",  # the retry judges the rewritten commit
    ]
    # No conflict round happened: nothing was sent as a conflict report.
    assert [report for report in agent.sent_conflicts if report] == []


async def test_rebase_conflict_in_a_fix_round_resolves_before_checks(
    settings: Settings,
) -> None:
    """A conflict is resolved by the persistent session, then checks run.

    The move onto the latest base stops with conflicts inside the fix round;
    the same implementer session gets the conflict report, resolves the marked
    files by editing them, and the continued rebase must land before the
    checks judge anything. No human is asked anything on the way.
    """
    settings.static_check_command = "make lint"
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.escalation_threshold = 2  # authorize the fix round before escalating
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    # Round 1 moves cleanly and the checks fail; the fix round's move stops
    # with a conflict; the push round moves cleanly again.
    provider.rebases = [
        RebaseResult(status="noop"),
        _conflict_step,
        RebaseResult(status="noop"),
    ]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order, fail_stages={"precommit": 1})

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert provider.order == [
        "rebase",
        "gate:precommit",
        "rebase",
        "continue",
        "gate:precommit",
        "gate:prepush",
    ]
    # The conflict went through the same persistent session, exactly once.
    conflicts = [report for report in agent.sent_conflicts if report]
    assert len(conflicts) == 1
    assert conflicts[0].conflicts == ["README.md"]
    assert conflicts[0].base_branch == "main"
    # The session was reattached for the conflict round, on top of the two
    # code rounds (initial + fix).
    assert agent.opened == [run_id, run_id, run_id]
    # The marked file was resolved in place: markers gone, both sides kept.
    readme = (settings.workspaces_dir / run_id / "README.md").read_text(encoding="utf-8")
    assert "<<<<<<<" not in readme
    assert "The agent's line." in readme
    assert "The upstream line." in readme
    # Conflicts produce no human interrupt — the run simply finished.
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    messages = [event.message or "" for event in await store.list_events(run_id)]
    assert any("stopped with 1 conflict(s)" in message for message in messages)
    assert any("conflicts were resolved" in message for message in messages)


async def test_test_stage_rebase_conflict_resolves_before_push(
    settings: Settings,
) -> None:
    """A conflict at the single post-commit move resolves before the tests."""
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    # Only the test stage has checks, so it is the gate that actually runs.
    provider.rebases = [_conflict_step]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert provider.order == ["rebase", "continue", "gate:prepush"]
    conflicts = [report for report in agent.sent_conflicts if report]
    assert len(conflicts) == 1
    assert conflicts[0].conflicts == ["README.md"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_rebase_conflict_does_not_count_as_a_gate_failure(
    settings: Settings,
) -> None:
    """A resolved conflict is not a failed gate round and never escalates."""
    settings.static_check_command = "make lint"
    settings.escalation_threshold = 2  # one gate failure must not be enough
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert [report for report in agent.sent_conflicts if report] != []
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_unresolved_rebase_conflicts_fail_the_run(
    settings: Settings,
) -> None:
    """A rebase the implementer cannot land fails the run — no pause, no checks.

    The conflict bound is `checks_attempts` sends per rebase. With one attempt
    spent and the move still conflicted, the run fails with the latest
    report; no check ever ran against the half-moved workspace and no human
    was interrupted.
    """
    settings.static_check_command = "make lint"
    settings.checks_attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    provider.continues = [_UNRESOLVED]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    failed = await store.get_run(run_id)
    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert "could not be completed within 1 conflict-resolution attempt" in (
        failed.error or ""
    )
    assert "whole conflict hunk" in (failed.error or "")
    # Exactly one bounded send; the checks never ran; nothing was asked.
    conflicts = [report for report in agent.sent_conflicts if report]
    assert len(conflicts) == 1
    assert provider.order == ["rebase", "continue"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    assert agent.closed == [run_id]


async def test_rebase_conflict_agent_question_fails_the_run(
    settings: Settings,
) -> None:
    """A question during a conflict round is terminal, never a clarify pause."""
    settings.static_check_command = "make lint"
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]

    class QuestioningAgent(FakeAgent):
        async def send(self, *args, **kwargs):
            if kwargs.get("conflict_report"):
                return AgentResult(
                    status="question", question="Which side should win?"
                )
            return await super().send(*args, **kwargs)

    agent = QuestioningAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    failed = await store.get_run(run_id)
    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert "asked a question" in (failed.error or "")
    assert "autonomous" in (failed.error or "")
    assert "Which side should win?" in (failed.error or "")
    assert provider.order == ["rebase"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    assert agent.closed == [run_id]


async def test_rebase_failure_fails_the_run(settings: Settings) -> None:
    """A move that cannot even start (fetch, missing base) fails clearly."""

    def _failing(workspace: Path) -> RebaseResult:
        raise GitError("the base branch 'gone' does not exist on the upstream mirror")

    settings.static_check_command = "make lint"
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_failing]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    failed = await store.get_run(run_id)
    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert "the base branch 'gone' does not exist" in (failed.error or "")
    assert provider.order == ["rebase"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    assert agent.closed == [run_id]


async def test_checks_stage_rebase_move_is_reflected_in_the_diff(
    settings: Settings,
) -> None:
    """A base that moves before the gates shows up in the stored/API diff.

    The upstream lands and the run commit is replayed onto it; the rebased
    run diffs from the moved base, so the upstream file is part of the base —
    not part of the run's change.
    """

    def _upstream_lands(workspace: Path) -> RebaseResult:
        base = _git("rev-parse", "HEAD~1", cwd=workspace)
        _git("checkout", "--quiet", "-b", "of-upstream", base, cwd=workspace)
        (workspace / "upstream.txt").write_text("upstream change\n", encoding="utf-8")
        _git("add", "upstream.txt", cwd=workspace)
        _git("commit", "--quiet", "-m", "Upstream change", cwd=workspace)
        tip = _git("rev-parse", "HEAD", cwd=workspace)
        _git("checkout", "--quiet", "main", cwd=workspace)
        _git("rebase", "--quiet", "--onto", "of-upstream", base, cwd=workspace)
        head = _git("rev-parse", "HEAD", cwd=workspace)
        return RebaseResult(
            status="complete", base_branch="main", base_sha=tip, head_sha=head
        )

    settings.static_check_command = "make lint"
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_upstream_lands]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert finished.base_sha is not None

    events = await store.list_events(run_id)
    prepare = [
        event
        for event in events
        if event.type == "phase.finished" and event.data.get("phase") == "prepare"
    ][0]
    old_base = prepare.data["base_sha"]
    assert finished.base_sha != old_base
    messages = [event.message or "" for event in events]
    assert any("The base moved to" in message for message in messages)

    workspace = settings.workspaces_dir / run_id
    # The API diff is computed from the stored base: the upstream file is now
    # part of the base, so only the agent's change remains the run's diff.
    diff, files = await FixtureRepoProvider(settings).diff(workspace, finished.base_sha)
    assert "src/demo/factory_report.py" in files
    assert "upstream.txt" not in files
    assert "factory_report" in diff
    # Against the base the run started from, the same head would have carried
    # the upstream change as part of the run — the move is what moved it out.
    _, old_files = await FixtureRepoProvider(settings).diff(workspace, old_base)
    assert "upstream.txt" in old_files

    artifacts = [event for event in events if event.type == "artifact.updated"]
    assert artifacts
    assert "src/demo/factory_report.py" in artifacts[0].data["files"]
    assert "upstream.txt" not in artifacts[0].data["files"]


async def test_test_rebase_rewrite_refreshes_the_commit(
    settings: Settings,
) -> None:
    """A prepush move cannot leave a stale commit SHA in the run's record.

    The upstream lands and the run commit is replayed onto it — a new head.
    The gate must record the rewritten commit and recompute the committed
    diff metadata against the moved base before the run finishes.
    """

    def _upstream_replay(workspace: Path) -> RebaseResult:
        base = _git("rev-parse", "HEAD~1", cwd=workspace)
        _git("checkout", "--quiet", "-b", "of-upstream", base, cwd=workspace)
        (workspace / "upstream.txt").write_text("upstream change\n", encoding="utf-8")
        _git("add", "upstream.txt", cwd=workspace)
        _git("commit", "--quiet", "-m", "Upstream change", cwd=workspace)
        tip = _git("rev-parse", "HEAD", cwd=workspace)
        _git("checkout", "--quiet", "main", cwd=workspace)
        _git("rebase", "--quiet", "--onto", "of-upstream", base, cwd=workspace)
        head = _git("rev-parse", "HEAD", cwd=workspace)
        provider.saw = {"base": tip, "head": head}
        return RebaseResult(
            status="complete", base_branch="main", base_sha=tip, head_sha=head
        )

    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_upstream_replay]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    events = await store.list_events(run_id)
    committed = [
        event
        for event in events
        if event.type == "phase.finished" and event.data.get("phase") == "commit"
    ][0]
    stale = committed.data["commit_sha"]

    # The recorded commit follows the rewritten head, and the base follows
    # the upstream tip the run was moved onto.
    assert finished.commit_sha == provider.saw["head"]
    assert finished.commit_sha != stale
    assert finished.base_sha == provider.saw["base"]
    messages = [event.message or "" for event in events]
    assert any("rewrote the run commit" in message for message in messages)

    # The committed diff metadata was recomputed against the moved base: the
    # upstream file is part of the base, not part of the run.
    workspace = settings.workspaces_dir / run_id
    _, files = await FixtureRepoProvider(settings).diff(
        workspace, finished.base_sha
    )
    assert "src/demo/factory_report.py" in files
    assert "upstream.txt" not in files
    artifacts = [event for event in events if event.type == "artifact.updated"]
    assert artifacts
    assert artifacts[0].data["commit_sha"] == provider.saw["head"]
    assert "upstream.txt" not in artifacts[0].data["files"]
    assert "src/demo/factory_report.py" in artifacts[0].data["files"]


async def test_repo_checks_setup_command_reaches_the_gate(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    await store.replace_repo_checks(
        "owner/repo",
        [CheckSpec(name="lint", command="echo check").model_dump()],
        setup_command="echo install",
    )
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="Add a helper", repo="owner/repo"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

    finished = await store.get_run(run.id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert gate.calls
    assert gate.last_setup_command == "echo install"


# ── the reviewer's verdict between the gates and publication ────────────────


def _phase_order(events) -> list[str]:
    """The run's phases in the order their rounds started."""
    return [
        event.data.get("phase") for event in events if event.type == "phase.started"
    ]


async def test_reviewer_approval_gates_publication(settings: Settings) -> None:
    """The reviewer's approval is what publishes.

    Once both gates pass, the read-only reviewer judges the run's diff
    against the authoritative prompt — the plan along as context only —
    and its approval is what moves the run on to publication and the
    merge. Its round carries the full view: the fixture's own test file
    is in the context, tests included, exactly as the gates judged them.
    """
    settings.repo_connector = "pr-fixture"
    settings.pr_review = False  # the merge leg runs without the human pause
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, reviewer=reviewer
        )
        run = await store.create_run(
            RunCreate(task="Add a health check endpoint", repo="owner/name")
        )
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert finished.pr_number == 4
        assert finished.merged_sha == "merged-sha"

        # The verdict sits between the gates and publication: the reviewer
        # judged exactly once, after `tests` and before `publish`.
        order = _phase_order(await store.list_events(run.id))
        assert order.index("agent_review") == order.index("tests") + 1
        assert order.index("publish") == order.index("agent_review") + 1
        assert "merge" in order

        # The judged round carried the authoritative prompt, the plan as
        # context, the run's diff, and the full view.
        assert reviewer.sent_tasks == ["Add a health check endpoint"]
        assert reviewer.sent_plans == [{**DEFAULT_FAKE_PLAN, "pseudo_code": None}]
        assert "factory_report.py" in (reviewer.sent_diffs[0] or "")
        assert "tests/test_greeting.py" in reviewer.sent_contexts[0]
        # The graph owns the reviewer's session cleanup on success, like
        # every role's.
        assert reviewer.closed == [run.id]


async def test_an_implementer_rejection_recodes_alone(settings: Settings) -> None:
    """A rejection addressed to the implementer alone re-enters only it.

    The feedback names one actionable section — the implementer's — so the
    relay skips the drafter and the tester entirely: their sessions get no
    second round, the implementer's own session takes its section, and the
    amended single commit is rebased and both gates re-run before the
    reviewer judges again and approves. The rejection counted as one failed
    round on the gates' own counter.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(
        settings,
        script=[
            {
                "approved": False,
                "feedback": {
                    "drafter": "none",
                    "tester": "none",
                    "implementer": (
                        "Cover the report module's error behavior in the change."
                    ),
                },
            }
        ],
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            drafter=drafter,
            tester=tester,
            reviewer=reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        events = await store.list_events(run.id)
        order = _phase_order(events)
        first = order.index("agent_review")
        assert order[: first + 1] == [
            "prepare",
            "draft",
            "tester",
            "code",
            "commit",
            "rebase",
            "checks",
            "tests",
            "agent_review",
        ]
        # The relay skipped straight to the implementer's own node, and the
        # amended commit moved through the rebase and both gates before the
        # second judgment.
        assert order[first + 1 : first + 6] == [
            "code",
            "commit",
            "rebase",
            "checks",
            "tests",
        ]
        assert order.count("agent_review") == 2

        # The static selection named the implementer alone.
        rejected = [
            event
            for event in events
            if event.type == "phase.finished"
            and event.data.get("phase") == "agent_review"
            and event.data.get("approved") is False
        ]
        assert rejected[0].data["relay"] == ["implementer"]

        # Only the implementer re-ran: the drafter and the tester saw one
        # round each — their first — while the implementer's second round
        # carried its own section.
        assert drafter.sent_feedback == [None]
        assert tester.sent_feedback == [None]
        assert agent.sent_feedback == [
            None,
            "Cover the report module's error behavior in the change.",
        ]

        # The rejection counted as one failed round; the approval spent the
        # relay and its feedback, and nothing after it failed a gate.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["gate_failures"] == 1
        assert values["review_approved"] is True
        assert values["review_feedback"] is None
        assert values["relay_agents"] == []


async def test_a_tester_rejection_retests_and_recodes(settings: Settings) -> None:
    """A rejection addressed to the tester runs the tester, then the code.

    The tester's section is actionable and the implementer's is `none`:
    the relay re-enters the tester with its own section, and the
    implementer with the explicit `none` — the change it must answer sits
    upstream of it, in the rewritten tests — while the drafter, whose
    section is `none` too but is upstream of the last actionable one,
    never re-runs.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(
        settings,
        script=[
            {
                "approved": False,
                "feedback": {
                    "drafter": "none",
                    "tester": "The tests must pin the summary's exact wording.",
                    "implementer": "none",
                },
            }
        ],
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            drafter=drafter,
            tester=tester,
            reviewer=reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The relay entered the tester's own node, then the implementer's —
        # never the drafter's.
        order = _phase_order(await store.list_events(run.id))
        first = order.index("agent_review")
        assert order[first + 1 : first + 3] == ["tester", "code"]

        # The tester took its own section; the implementer took the
        # explicit `none`; the drafter never re-ran.
        assert drafter.sent_feedback == [None]
        assert tester.sent_feedback == [
            None,
            "The tests must pin the summary's exact wording.",
        ]
        assert agent.sent_feedback == [None, "none"]


async def test_a_drafter_rejection_re_plans_the_whole_relay(
    settings: Settings,
) -> None:
    """A plan out of line with the prompt re-plans the whole relay.

    The actionable section is the drafter's — a plan the reviewer judged
    out of line with the authoritative prompt — so every relay agent
    re-runs: the drafter with its own section, the tester with the
    explicit `none` and the re-drafted plan, and the implementer with the
    `none` and the same re-drafted plan. The re-validated plan rides the
    state into both downstream rounds.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    drafter = FakeDrafterAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(
        settings,
        script=[
            {
                "approved": False,
                "feedback": {
                    "drafter": (
                        "The plan must keep the task's report module at the "
                        "declared source path."
                    ),
                    "tester": "none",
                    "implementer": "none",
                },
            }
        ],
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            drafter=drafter,
            tester=tester,
            reviewer=reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The relay re-entered every agent, in relay order.
        order = _phase_order(await store.list_events(run.id))
        first = order.index("agent_review")
        assert order[first + 1 : first + 4] == ["draft", "tester", "code"]

        # The drafter took its own section; the tester and the implementer
        # took the explicit `none` — the change they must answer sits in
        # the re-drafted plan.
        assert drafter.sent_feedback == [
            None,
            "The plan must keep the task's report module at the declared "
            "source path.",
        ]
        assert tester.sent_feedback == [None, "none"]
        assert agent.sent_feedback == [None, "none"]
        # The re-drafted plan rode into both downstream rounds.
        assert tester.sent_plans[-1]["goal"] == "Add a report module to the demo app"
        assert agent.sent_plans[-1]["goal"] == "Add a report module to the demo app"


async def test_a_rejection_without_content_fails_the_run(settings: Settings) -> None:
    """A rejection that names nothing to change fails the run loudly.

    The rejection validates whole, like the drafter's plan: an all-`none`
    rejection is a loop without content, and a missing section is a
    feedback shape the relay cannot route. Both fail the run at the
    review, before any relay round runs, instead of silently looping.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        # The all-`none` rejection: no agent is owed a round, so there is
        # nothing to amend and nothing to re-run.
        blank = FakeReviewerAgent(
            settings,
            script=[
                {
                    "approved": False,
                    "feedback": {
                        "drafter": "none",
                        "tester": "none",
                        "implementer": "none",
                    },
                }
            ],
        )
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            reviewer=blank,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        failed = await store.get_run(run.id)
        assert failed is not None
        assert failed.status is RunStatus.FAILED
        assert "every feedback section is none" in (failed.error or "")
        # The failure belongs to the review: the run died at the judgment,
        # and no relay round followed it.
        order = _phase_order(await store.list_events(run.id))
        assert order[-1] == "agent_review"
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []

        # The missing-section rejection: the feedback shape the relay
        # cannot route fails the same way, naming the section.
        lopsided = FakeReviewerAgent(
            settings,
            script=[
                {
                    "approved": False,
                    "feedback": {"implementer": "Fix the summary's wording."},
                }
            ],
        )
        second_runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            reviewer=lopsided,
        )
        second = await store.create_run(RunCreate(task="Add a report"))
        claimed = await store.claim_next()
        assert claimed is not None
        assert claimed.id == second.id
        await second_runner.execute(claimed)

        failed_again = await store.get_run(second.id)
        assert failed_again is not None
        assert failed_again.status is RunStatus.FAILED
        assert "'drafter' section" in (failed_again.error or "")
        assert "none" in (failed_again.error or "")


async def test_a_verdict_without_its_shape_fails_the_run(settings: Settings) -> None:
    """A done round without the protocol's verdict fails the run loudly.

    The verdict is binary and shaped: a round that ends done but carries
    no `approved` boolean is a result-protocol breach, and the run fails
    at the review rather than guessing what the reviewer meant.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class VerdictlessReviewer(FakeReviewerAgent):
        """A reviewer whose round ends without the protocol's verdict."""

        async def send(self, handle, **kwargs):
            return AgentResult(status="done", text="I read the change.")

    reviewer = VerdictlessReviewer(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            reviewer=reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        failed = await store.get_run(run.id)
        assert failed is not None
        assert failed.status is RunStatus.FAILED
        assert "no usable verdict" in (failed.error or "")
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_a_reviewer_question_returns_to_the_reviewer(settings: Settings) -> None:
    """The reviewer asks through the shared clarify; asking is not rejecting.

    The question pauses the run tagged with its routing — the reviewer
    asked, the answer returns to `agent_review` — and the resumed round
    delivers the answer to the reviewer's own session alone. No feedback
    section exists, the failure count stands still, and the second round
    judges with the answer in context before approving.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    reviewer = FakeReviewerAgent(settings, ask=True)
    answer = (
        "No — the fixture's own tests are the connector's contract; judge "
        "the run's diff alone."
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, reviewer=reviewer
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].kind.value == "clarify"
        # The clarify payload routes the answer: who asked, and which node
        # the answer returns to.
        assert pending[0].payload["agent"] == "reviewer"
        assert pending[0].payload["return_to"] == "agent_review"

        # Asking counted as nothing: no verdict, no feedback, no failed
        # round — the keys the rejection would have written were never
        # written at all.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] == "reviewer"
        assert values.get("gate_failures", 0) == 0
        assert values.get("review_feedback") is None
        assert values.get("relay_agents", []) == []

        await store.answer_interrupt(run.id, pending[0].id, answer)

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The answer returned to the reviewer's own session: the same fake
        # session judged twice, the second round with the answer in it,
        # and the routing is spent once the verdict lands.
        assert reviewer.opened == [run.id, run.id]
        assert reviewer.sent_answers == [None, answer]
        assert reviewer.closed == [run.id]

        order = _phase_order(await store.list_events(run.id))
        assert order.count("agent_review") == 2
        assert order[-1] == "done"
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["review_approved"] is True
        assert values.get("gate_failures", 0) == 0
