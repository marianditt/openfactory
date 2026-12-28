import asyncio
import re
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.accounts import Accounts
from openfactory.agents.base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResultDone,
    AgentRole,
)
from openfactory.api.routes import router
from openfactory.automation.runner import GraphRunner
from openfactory.checks import CheckResult, GateOutcome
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
    CommitDecision,
    DelegateDecision,
    InterruptKind,
    InterruptStatus,
    RunCreate,
    RunStatus,
)
from openfactory.quality import Finding, QualityOutcome
from openfactory.store import Store
from openfactory.testing import (
    FakeAgent,
    FakeGate,
    FakeImplementationReviewerAgent,
    FakeOrchestratorAgent,
    FakeTesterAgent,
    FixtureRepoProvider,
)
from openfactory.testing.agents import DEFAULT_FAKE_BRIEF, malformed_result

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
    return step if callable(step) else (lambda workspace: step)  # noqa: ARG005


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
        self, workspace: Path, *, repo_ref: str | None, title: str, body: str  # noqa: ARG002
    ) -> PullRequest | None:
        return PullRequest(number=4, url="https://example.test/pull/4", state="open")

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str  # noqa: ARG002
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


async def _drive(settings: Settings, store: Store, agent, gate, **roles) -> str:
    """Run one task through the graph to a terminal state; return the run id."""
    recorder = EventRecorder(store, EventBus())
    async with AsyncSqliteSaver.from_conn_string(
        str(settings.checkpoints_db)
    ) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate, **roles
        )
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
        assert pending[0].payload["return_to"] == "implementer"

        # The checkpoint carries the routing across the pause: which role
        # asked.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question"] == "Should I add a unit test for the new module?"
        assert values["question_agent"] == "implementer"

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
        assert agent.sent_runs == [run.id, run.id]
        assert agent.sent_answers == [None, "Yes, add a test"]
        assert agent.closed_runs == [run.id]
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
            "prepare", "orchestrator", "tester", "clarify", "implementer", "commit", "rebase",
            "checks", "tests", "done",
        } <= phases


@pytest.mark.parametrize(
    "expected",
    ["Routing round", "Writing tests", "Running checks (1)", "Running tests (1)"],
)
async def test_phases_are_announced_in_consistent_wording(
    settings: Settings, expected: str
) -> None:
    settings.checks = [
        CheckSpec(name="static", command="make lint"),
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
    ]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    run_id = await _drive(
        settings,
        store,
        FakeAgent(settings, ask=False),
        FakeGate(settings),
        orchestrator=FakeOrchestratorAgent(settings),
        tester=FakeTesterAgent(settings),
    )

    assert expected in [event.message for event in await store.list_events(run_id)]


async def test_the_orchestrator_brief_reaches_each_delegate(settings: Settings) -> None:
    """A fake-driven run walks orchestrator → tester → orchestrator → code
    → orchestrator → commit.

    The orchestrator routes and relays only: each round produces a validated
    routing — a delegate and its brief, or the structured commit decision.
    The brief rides the checkpointed state into the chosen delegate's
    session, while the task beside it stays exactly what the human typed.
    The tester gets the first brief, the implementer the second, and the
    third round commits both delegates' work.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            tester=tester,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # Every orchestrator round saw the authoritative task; the decisions
        # followed TDD: the tester first, then the implementer, then the
        # commit that finishes the relay.
        assert orchestrator.sent_tasks == [
            "Add a health check endpoint",
            "Add a health check endpoint",
            "Add a health check endpoint",
        ]
        assert [decision["role"] for decision in orchestrator.decisions] == [
            "tester",
            "implementer",
            "commit",
        ]
        # The commit decision carries its structured instruction — message,
        # version impact, and the merge request's title and description —
        # and no brief.
        commit_decision = orchestrator.decisions[2]
        assert commit_decision["brief"] is None
        assert commit_decision["commit"]["message"]
        assert commit_decision["commit"]["version"] in ("patch", "minor", "major")
        assert commit_decision["commit"]["mr_title"]
        assert commit_decision["commit"]["mr_description"]
        assert tester.sent_briefs == [DEFAULT_FAKE_BRIEF]
        assert agent.sent_tasks == ["Add a health check endpoint"]
        assert agent.sent_briefs == [orchestrator.decisions[1]["brief"]]
        assert agent.sent_answers == [None]

        # Each delegate reported back: the orchestrator's second and third
        # rounds carried the previous delegate's result — and only the
        # orchestrator ever sees it. The changed paths were derived from the
        # workspace's before/after diff, never reported by the agents.
        assert [
            (result.role, result.changed_files) if result else (None, None)
            for result in orchestrator.sent_delegate_results
        ] == [
            (None, None),
            ("tester", ["tests/test_factory_report.py"]),
            ("implementer", ["src/demo/factory_report.py"]),
        ]

        # The run walked the relay in order: prepare, orchestrator, tester,
        # orchestrator, implementer, orchestrator, commit.
        events = await store.list_events(run.id)
        order = [
            event.data.get("phase")
            for event in events
            if event.type == "phase.started"
        ]
        assert order[:7] == [
            "prepare",
            "orchestrator",
            "tester",
            "orchestrator",
            "implementer",
            "orchestrator",
            "commit",
        ]

        # The orchestrator's commit message rides the run's single commit,
        # and its structured instruction rides the checkpoint for publish.
        workspace = settings.workspaces_dir / run.id
        assert (
            _git("log", "-1", "--format=%s", cwd=workspace)
            == "Add the report module for: Add a health check endpoint"
        )
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["commit_decision"] is not None
        assert values["commit_decision"].version == "minor"
        assert values["commit_decision"].mr_title.startswith("Add the report module")
        # The commit decision spent the per-role delegate counters: the
        # relay's rounds reset the moment the orchestrator chose commit.
        assert values["tester_rounds"] == 0
        assert values["implementer_rounds"] == 0


async def test_the_implementer_never_sees_a_test_path(settings: Settings) -> None:
    """The information barrier, end to end on a fake-driven run.

    The fixture declares `tests/**` and carries a test file; the run's own
    tester adds its falsifying test at the same declared path. The
    implementer's rounds — first round, and every listing after — carry
    the blind context: no test path appears in it, not even the one the
    run's tester wrote, while the orchestrator's round keeps the full one.
    The gates still run and pass, and both test files sit in the
    workspace, exactly as their authors left them.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]  # the gates really run
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    orchestrator = FakeOrchestratorAgent(settings)
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            gate=gate,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The orchestrator read the full repository — and read it fresh
        # every round: its first listing names the fixture's test file, and
        # its third, recomputed after both delegates ran, still names the
        # fixture's test and now also the files the relay itself wrote.
        assert len(orchestrator.sent_views) == 3
        assert "tests/test_greeting.py" in orchestrator.sent_views[0]
        assert "tests/test_greeting.py" in orchestrator.sent_views[1]
        assert "tests/test_greeting.py" in orchestrator.sent_views[2]
        assert "tests/test_factory_report.py" in orchestrator.sent_views[2]
        assert "src/demo/factory_report.py" in orchestrator.sent_views[2]

        # No round of the implementer's ever names a test path — not the
        # fixture's, not the run's own tester's, nor the relayed brief.
        # (The README is an ordinary file in its view and may mention the
        # tests directory in prose — the barrier hides test paths, not
        # the repo's own documentation.)
        assert agent.sent_views
        for context in agent.sent_views:
            assert "tests/test_greeting.py" not in context
            assert "test_greeting" not in context
            assert "test_factory_report" not in context
        for brief in agent.sent_briefs:
            assert brief is not None
            assert "tests/" not in brief
            assert "test_greeting" not in brief
            assert "test_factory_report" not in brief
        # The source it works on is all there.
        assert "src/demo/greeting.py" in agent.sent_views[0]
        assert "README.md" in agent.sent_views[0]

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

    The tester runs after the orchestrator's first round and before the
    implementer, works from the orchestrator's brief alone, and writes its
    tests at a path the manifest declares — before any implementation
    exists to test. The test it writes falsifies a buggy implementation:
    it asserts the brief's acceptance behavior, so code that does not meet
    the brief fails against it.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            tester=tester,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The relay in order: the orchestrator delegates to the tester, the
        # tests are written from its brief, the orchestrator delegates to
        # the implementer, and only then does the implementer code.
        events = await store.list_events(run.id)
        order = [
            event.data.get("phase")
            for event in events
            if event.type == "phase.started"
        ]
        assert order[:5] == [
            "prepare",
            "orchestrator",
            "tester",
            "orchestrator",
            "implementer",
        ]

        # The tester's one round carried the orchestrator's brief, and no
        # implementation existed yet when it wrote the tests.
        assert tester.sent_briefs == [DEFAULT_FAKE_BRIEF]
        assert tester.saw_source == [False]

        # The tests sit at the manifest's declared path and assert the
        # brief's acceptance behavior.
        test = settings.workspaces_dir / run.id / "tests" / "test_factory_report.py"
        assert "OpenFactory" in test.read_text(encoding="utf-8")


async def test_the_tester_never_sees_a_source_path(settings: Settings) -> None:
    """The tester's side of the information barrier, end to end.

    Its listing is the manifest's declared test paths alone: the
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

        assert len(tester.sent_views) == 1
        context = tester.sent_views[0]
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
        assert tester.sent_runs == [run.id, run.id]
        assert tester.sent_answers == [None, answer]
        assert (workspace / "tests" / "test_factory_report.py").exists()
        # The implementer never saw the tester's Q&A: its single round
        # carried the plan, not the answer.
        assert agent.sent_answers == [None]


async def test_tester_changes_outside_the_declared_globs_escalate(
    settings: Settings,
) -> None:
    """The declared test globs bound what the tester may change.

    The changed files are derived from the workspace — the tester never
    reports them — so a rogue write to a path no declared glob names is
    caught from the real file change: the round is never accepted and the
    first violation escalates to the human, uncounted, before any code round
    runs.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    rogue = FakeTesterAgent(settings, rogue_files=["src/demo/rogue.py"])
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, tester=rogue
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "view_violation"
        assert "src/demo/rogue.py" in (pending[0].body or "")
        assert "tests/**" in (pending[0].body or "")

        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("attempts", 0) == 0
        assert (snapshot.values or {}).get("tester_rounds", 0) == 0
        violation = (snapshot.values or {}).get("view_violation")
        assert violation is not None
        assert violation.role == "tester"
        assert violation.offenders == ["src/demo/rogue.py"]

        # The violation belongs to the testing phase: no code round ran.
        events = await store.list_events(run.id)
        phases = {
            event.data.get("phase") for event in events if event.type == "phase.started"
        }
        assert phases == {"prepare", "orchestrator", "tester", "escalation"}
        assert agent.sent_runs == []

        # Cancel ends the run as cancelled, not failed.
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_an_implementer_change_at_a_test_path_escalates(
    settings: Settings,
) -> None:
    """The implementer's side of the barrier, enforced on real changes.

    The implementer's changed files are derived from the workspace — never
    reported — and a derived change at a declared test path is never
    accepted: the first violation escalates to the human at once, with
    nothing counted, even when the tool denies were bypassed.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False, rogue_files=["tests/test_greeting.py"])

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            tester=tester,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "view_violation"
        assert "tests/test_greeting.py" in (pending[0].body or "")
        assert "tests/**" in (pending[0].body or "")

        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("attempts", 0) == 0
        assert (snapshot.values or {}).get("implementer_rounds", 0) == 0
        violation = (snapshot.values or {}).get("view_violation")
        assert violation is not None
        assert violation.role == "implementer"
        assert violation.offenders == ["tests/test_greeting.py"]

        events = await store.list_events(run.id)
        phases = {
            event.data.get("phase") for event in events if event.type == "phase.started"
        }
        assert phases == {"prepare", "orchestrator", "tester", "implementer", "escalation"}
        assert "commit" not in phases
        assert "Changes refused: outside implementer view" in [e.message for e in events]


async def test_a_rogue_write_before_a_question_escalates_too(
    settings: Settings,
) -> None:
    """A round that only asks is guarded the same way.

    The question path diffs the workspace too: a rogue write made before
    the agent asks its question cannot slip through unattributed — the
    guard fires on the real file change, exactly as on a done round, and
    escalates to the human instead of failing the run.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class RogueBeforeQuestion(FakeTesterAgent):
        async def send(self, *, request, emit):
            inp = request.for_role(self.agent)
            if not inp.answer:
                target = inp.workspace / "src" / "demo" / "rogue.py"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("rogue\n", encoding="utf-8")
                await self._log(emit, "Writing src/demo/rogue.py before asking.")
                return AgentQuestion(
                    agent=self.agent,
                    question="Should the tests import the module through its public package path?",
                )
            return await super().send(request=request, emit=emit)

    rogue = RogueBeforeQuestion(settings)
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            tester=rogue,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "view_violation"
        assert "src/demo/rogue.py" in (pending[0].body or "")
        # The question never paused the run; the violation did.
        assert agent.sent_runs == []


async def test_a_view_violation_escalation_continue_is_surgical(
    settings: Settings,
) -> None:
    """A view-violation Continue clears only that flag, like a conflict.

    Every violation is the human's to judge: nothing is counted, the
    offending files stay in place, and the orchestrator gets another round
    to direct them away. Cancel ends the run as cancelled, not failed.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class RepeatRogue(FakeAgent):
        writes = 0

        async def send(self, *, request, emit):
            await super().send(request=request, emit=emit)
            self.writes += 1
            rogue = request.workspace / "tests" / "test_greeting.py"
            rogue.write_text(f"rogue {self.writes}\n", encoding="utf-8")
            await self._log(emit, f"Writing {rogue.relative_to(request.workspace)}")
            return AgentDone(
                agent=self.agent,
                text="Implemented the requested change.",
                payload=AgentResultDone(
                    agent=self.agent, summary="Implemented the requested change"
                ),
            )

    orchestrator = FakeOrchestratorAgent(
        settings,
        delegate={"role": "implementer", "brief": "Implement inside the source view."},
    )
    agent = RepeatRogue(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "view_violation"
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("attempts", 0) == 0
        assert (snapshot.values or {}).get("implementer_rounds", 0) == 0
        assert (snapshot.values or {}).get("view_violation") is not None

        # Continue re-enters the orchestrator; the still-roguish implementer
        # violates again, so the human is asked again with nothing counted.
        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "view_violation"
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("attempts", 0) == 0
        assert (snapshot.values or {}).get("implementer_rounds", 0) == 0
        assert (snapshot.values or {}).get("view_violation") is not None

        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_orchestrator_question_round_returns_to_orchestrator(
    settings: Settings,
) -> None:
    """An orchestrator question resumes its own session at `orchestrator`.

    The question pauses through clarify tagged with its routing — the
    orchestrator asked, the answer returns to `orchestrator` — and the
    resumed round delivers the answer to the orchestrator's session alone:
    no delegate receives the question or its answer, and no delegation
    happens until the orchestrator is satisfied.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    orchestrator = FakeOrchestratorAgent(settings, ask=True)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    answer = "Cover it; the fixture's demo module is the target"

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            tester=tester,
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
        assert pending[0].payload["agent"] == "orchestrator"
        assert pending[0].payload["return_to"] == "orchestrator"

        # The checkpoint carries the routing across the pause: the
        # orchestrator asked, and no decision exists yet.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] == "orchestrator"
        assert values["delegate"] is None
        assert values["brief"] is None

        await store.answer_interrupt(run.id, pending[0].id, answer)

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The answer returned to the asking role's own session: the same
        # fake orchestrator session asked, took the answer, and delegated —
        # then ran one orchestration round after each delegate before
        # committing the relay's work.
        assert orchestrator.sent_runs == [run.id, run.id, run.id, run.id]
        assert orchestrator.sent_answers == [None, answer, None, None]
        # Neither delegate saw the orchestrator's Q&A.
        assert tester.sent_answers == [None]
        assert agent.sent_answers == [None]
        assert tester.sent_briefs == [DEFAULT_FAKE_BRIEF]

        # The routing is spent once the resumed orchestration round delegates
        # and its brief is consumed by the implementer.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] is None
        assert values["delegate"] is None
        # The relay completed: the last decision committed the work, and the
        # commit node spent the decision.
        assert orchestrator.decisions[-1]["role"] == "commit"
        assert values["commit_decision"] is not None


async def test_unshaped_delegate_decisions_escalate_instead_of_failing(
    settings: Settings,
) -> None:
    """The result protocol is a contract: a decision without its shape —
    an unknown role, or a missing or empty brief — is never guessed into a
    routing. After one in-session correction it escalates to the human,
    uncounted, rather than failing the run."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        for decision in ({"role": "planner", "brief": "Do something"}, {"role": "implementer"}, {"role": "tester", "brief": "  "}):
            orchestrator = FakeOrchestratorAgent(settings, delegate=decision)
            runner = GraphRunner(
                settings, store, recorder, FakeAgent(settings, ask=False),
                checkpointer, orchestrator=orchestrator,
            )
            run = await store.create_run(RunCreate(task="Add a health check endpoint"))
            claimed = await store.claim_next()
            assert claimed is not None
            await runner.execute(claimed)

            parked = await store.get_run(run.id)
            assert parked is not None
            assert parked.status is RunStatus.NEEDS_INPUT
            pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
            assert [item.kind.value for item in pending] == ["escalation"]
            assert pending[0].payload["origin"] == "protocol_breach"
            assert "no usable delegate decision" in (pending[0].body or "")
            assert len(orchestrator.sent_answers) == 2
            # The correction rides its own inbox section, never the human's
            # answer channel: two sends, two corrections, the breach text in
            # the second.
            assert len(orchestrator.sent_corrections) == 2
            assert "no usable delegate decision" in (orchestrator.sent_corrections[1] or "")
            assert orchestrator.sent_corrections[0] is None
            events = await store.list_events(run.id)
            phases = {
                event.data.get("phase")
                for event in events
                if event.type == "phase.started"
            }
            assert phases == {"prepare", "orchestrator", "escalation"}
            snapshot = await runner.graph.aget_state(
                {"configurable": {"thread_id": run.id}}
            )
            assert (snapshot.values or {}).get("attempts", 0) == 0
            assert (snapshot.values or {}).get("protocol_breach") is not None


async def test_an_implementer_brief_naming_a_test_path_is_relayed(
    settings: Settings,
) -> None:
    """Path mentions in a brief are pointers, not content leaks.

    The orchestrator sees the full repository and may name declared test
    paths in an implementer brief (or source paths in a tester brief). Only
    file *content* is gated by the role views, so mentioning a test path does
    not fail the run or park it on the human.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    brief = "Update tests/test_greeting.py to cover the new behavior."

    class OnceThenCommit(FakeOrchestratorAgent):
        calls = 0

        async def send(self, *, request, emit):
            self.calls += 1
            if self.calls == 1:
                return await super().send(request=request, emit=emit)
            await self._log(emit, "The work is done; committing it.")
            return AgentDone(
                agent=AgentRole.ORCHESTRATOR,
                text="Committing the relay's work.",
                payload=AgentResultDone(
                    agent=AgentRole.ORCHESTRATOR,
                    summary="Committed the relay's work",
                    delegate=DelegateDecision(
                        role="commit",
                        commit=CommitDecision(
                            message="Add the report module",
                            version="patch",
                            mr_title="Add the report module",
                            mr_description="The relay's completed work.",
                        ),
                    ),
                ),
            )

    orchestrator = OnceThenCommit(
        settings, delegate={"role": "implementer", "brief": brief}
    )
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert agent.sent_briefs == [brief]
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_a_commit_decision_during_an_unresolved_conflict_escalates(
    settings: Settings,
) -> None:
    """Committing past an unresolved conflict is never executed — and never
    a run failure.

    The orchestrator is instructed (skill and conflict-round prompt) that
    commit is unavailable while a rebase is stopped. If it chooses commit
    anyway, the decision is not routed, nothing is counted, and the first
    violation escalates to the human with the conflict still in place:
    Continue returns the orchestrator to the conflict (a repeat violation
    escalates again, immediately), Cancel ends the run.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 3  # the conflict itself stays below the gate bound
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    agent = FakeAgent(settings, ask=False)

    class CommittingThroughConflict(FakeOrchestratorAgent):
        """Follows the default relay, but answers a conflict with commit."""

        async def send(self, **kwargs):
            request = kwargs["request"]
            if request.for_role(AgentRole.ORCHESTRATOR).conflict_report is not None:
                await self._log(
                    kwargs["emit"], "The work is done; committing it."
                )
                return AgentDone(
                    agent=AgentRole.ORCHESTRATOR,
                    text="Committing the relay's work.",
                    payload=AgentResultDone(
                        agent=AgentRole.ORCHESTRATOR,
                        summary="Committed the relay's work",
                        delegate=DelegateDecision(
                            role="commit",
                            commit=CommitDecision(
                                message="Add the report module",
                                version="patch",
                                mr_title="Add the report module",
                                mr_description="The relay's completed work.",
                            ),
                        ),
                    ),
                )
            return await super().send(**kwargs)

    orchestrator = CommittingThroughConflict(settings)
    gate = RecordingGate(settings, provider.order)
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            gate=gate,
        )
        run = await store.create_run(RunCreate(task="Add a scripted helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        run_id = run.id

        # The first violation is the human's to judge — immediately, uncounted.
        paused = await store.get_run(run_id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run_id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "conflict_ignored"
        assert "unresolved conflicts" in (pending[0].body or "")
        # The violation counted nothing: the stopped rebase's single attempt
        # is all that exists.
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run_id}}
        )
        assert (snapshot.values or {}).get("attempts", 0) == 1
        assert (snapshot.values or {}).get("conflict_ignored") is True
        # The conflict was never continued, and no gate ever judged the
        # half-moved workspace.
        assert provider.order == ["rebase"]

        # Continue is surgical: only the violation flag clears — the
        # conflict stays, the counters keep their counts — and the
        # orchestrator, still pressed by the same fake, violates again at
        # once. Every violation is a first violation.
        await store.answer_interrupt(run_id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        pending = await store.list_interrupts(run_id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "conflict_ignored"
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run_id}}
        )
        assert (snapshot.values or {}).get("attempts", 0) == 1
        assert provider.order == ["rebase"]

        # The run can leave the loop the way it always could.
        await store.answer_interrupt(run_id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        cancelled = await store.get_run(run_id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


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
        assert {"prepare", "orchestrator", "tester", "implementer"} <= phases
        resolved = [
            event
            for event in events
            if event.type == "log" and event.data.get("apps") is not None
        ]
        assert resolved
        assert resolved[0].data["apps"] == [
            {"name": "demo", "path": "src/demo", "tests": ["tests/**"]}
        ]


async def test_checks_failure_feeds_report_back_to_the_orchestrator(
    settings: Settings,
) -> None:
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2  # authorize one relay round before escalating
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    gate = FakeGate(settings, fail_times=1)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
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

        # The raw failing report went only to the orchestrator's session and
        # the human-facing event stream; the implementer got the
        # orchestrator's brief instead, never the report.
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 1
        assert 'Check "static" failed:' in reports[0]
        assert "fake failure #1" in reports[0]
        assert agent.sent_reports == [None, None]
        assert tester.sent_briefs == [DEFAULT_FAKE_BRIEF]
        assert agent.sent_briefs == [
            orchestrator.decisions[1]["brief"],
            orchestrator.decisions[3]["brief"],
        ]
        assert orchestrator.decisions[2]["role"] == "commit"
        assert orchestrator.decisions[3]["role"] == "implementer"
        assert orchestrator.decisions[4]["role"] == "commit"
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
        # The failed gate looped back through orchestrator → implementer →
        # orchestrator → commit, reattaching each role's own session; the
        # tester's initial round was spent.
        assert orchestrator.sent_runs == [run.id] * 5
        assert tester.sent_runs == [run.id]
        assert agent.sent_runs == [run.id, run.id]
        assert agent.closed_runs == [run.id]
        order = [
            event.data["phase"]
            for event in events
            if event.type == "phase.started"
        ]
        assert order[:9] == [
            "prepare", "orchestrator", "tester", "orchestrator", "implementer",
            "orchestrator", "commit", "rebase", "checks",
        ]
        assert order[9:14] == ["orchestrator", "implementer", "orchestrator", "commit", "rebase"]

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
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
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
    settings.attempts = 2  # authorize one relay round before escalating
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=1)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            gate=gate,
        )
        run = await store.create_run(RunCreate(task="Add a tested helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # One failed test round, one orchestrator-led delegation, then a
        # passing test. The raw report reached only the orchestrator; the
        # implementer received its brief instead.
        assert len(_gate_events(await store.list_events(run.id), "tests")) == 2
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 1
        assert 'Check "tests" failed:' in reports[0]
        assert "fake failure #1" in reports[0]
        assert agent.sent_reports == [None, None]
        assert orchestrator.decisions[-2]["role"] == "implementer"
        assert orchestrator.decisions[-1]["role"] == "commit"
        assert agent.sent_briefs[-1] == orchestrator.decisions[-2]["brief"]


async def test_checks_exhaustion_escalates_then_cancel_cancels(settings: Settings) -> None:
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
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
        assert [item.kind.value for item in pending] == ["escalation"]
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
        assert [item.kind.value for item in pending] == ["escalation"]
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        cancelled_run = await store.get_run(run.id)
        assert cancelled_run is not None
        assert cancelled_run.status is RunStatus.CANCELLED
        assert cancelled_run.error == "cancelled by user"
        # The cancel path closes the session and leaves no pending decision.
        assert agent.closed_runs == [run.id]
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_five_unresolved_gate_failures_reach_the_default_bound(
    settings: Settings,
) -> None:
    """The unset bound is 5: four failures authorize relays, the fifth asks.

    The default is what production runs with, so it is pinned here: a
    failing gate round below the bound must not escalate — only the fifth
    unresolved failure pauses the run for a Continue/Cancel decision.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    # attempts stays unset — the default is the value under test.
    assert settings.attempts == 5
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            gate=gate,
        )
        run = await store.create_run(RunCreate(task="Outlast the relay rounds"))
        claimed = await store.claim_next()
        assert claimed is not None

        await runner.execute(claimed)

        # The fifth unresolved failure is what pauses the run for a decision.
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert "5 attempt(s)" in (pending[0].body or "")
        # The gate ran five failing rounds; only the first four reports went
        # back to the orchestrator as authorized delegation rounds.
        assert gate.calls["precommit"] == 5
        # Both raw reports reached the orchestrator alone — with their
        # per-round numbering; the implementer got only relayed briefs.
        assert agent.sent_reports == [None, None, None, None, None]
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 4
        for report in reports:
            assert 'Check "static" failed:' in report
            assert "fake failure" in report


async def test_the_relay_that_never_commits_escalates_at_the_delegate_bound(
    settings: Settings,
) -> None:
    """An orchestrator that never chooses commit cannot loop the relay forever.

    Each delegate role gets the bound's worth of rounds since the last
    commit; the call past it — above the threshold — escalates with a
    `delegates` origin, on its own counter: no gate ran, no attempt was
    spent, and the delegate results still reported back to the orchestrator
    every round. Continue resets the delegate counters like it resets the
    attempts, and the loop escalates again on the next past-bound call.
    """
    settings.attempts = 2  # two implementer rounds allowed; the third asks
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    # Always the implementer, never the tester, never commit.
    orchestrator = FakeOrchestratorAgent(settings, role="implementer")

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
        )
        run = await store.create_run(RunCreate(task="Loop the relay forever"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        # The third implementer call — past the bound of two — is what asks.
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "delegates"
        assert "called the tester 0 time(s)" in (pending[0].body or "")
        assert "and the implementer 3 time(s)" in (pending[0].body or "")
        assert "past the 2-round bound" in (pending[0].body or "")
        # The delegate bound is its own counter: no gate ran and no attempt
        # was spent — the run never reached a commit to gate.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["implementer_rounds"] == 3
        # The tester was never called and no gate ever failed: neither
        # counter was ever written.
        assert values.get("tester_rounds", 0) == 0
        assert values.get("attempts", 0) == 0
        # Every completed round reported back to the orchestrator — the
        # hub always saw the implementer's result before deciding again.
        assert [
            result.role if result else None
            for result in orchestrator.sent_delegate_results
        ] == [None, "implementer", "implementer"]

        # Continue resets the delegate counters: a full fresh batch of
        # rounds before the human is asked again.
        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "delegates"
        assert "and the implementer 3 time(s)" in (pending[0].body or "")

        # The run can leave the loop the way it always could.
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert agent.closed_runs == [run.id]


async def test_continue_resets_the_attempt_count(settings: Settings) -> None:
    """Continue grants a fresh batch of attempts before asking again."""
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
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
        assert [item.kind.value for item in pending] == ["escalation"]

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
    without returning to the implementer and without resetting the attempt count.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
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
        assert pending[0].kind is InterruptKind.ESCALATION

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
        opens_before = len(agent.sent_runs)
        await store.requeue_for_verification(run.id)
        queued = await store.claim_next()
        assert queued is not None
        assert queued.resume_verify is True
        await runner.execute(queued)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        # No new code/fix round was sent (no agent session opened for code).
        assert len(agent.sent_runs) == opens_before
        events = await store.list_events(run.id)
        types = [e.type for e in events]
        assert "run.resumed_verification" in types
        assert "Resuming verification: rebasing and rerunning checks" in [
            e.message for e in events
        ]


async def test_resume_verification_failure_escalates_immediately(settings: Settings) -> None:
    """A gate failure after verification resume escalates directly (no count reset)."""
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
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

        opens_before = len(agent.sent_runs)
        await store.requeue_for_verification(run.id)
        queued = await store.claim_next()
        assert queued is not None
        await runner.execute(queued)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        # No code prompt; escalated directly.
        assert len(agent.sent_runs) == opens_before
        pending2 = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending2) == 1
        assert pending2[0].kind is InterruptKind.ESCALATION

async def test_escalation_free_text_is_not_an_action(settings: Settings) -> None:
    """Only the defined 'Cancel' choice cancels a run — never prose.

    Free text is reserved for agents, so an unrecognized answer takes the
    non-destructive branch (continue) and the human is asked again.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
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
        assert [item.kind.value for item in pending] == ["escalation"]

        # Prose that used to read as "give up" must keep the run alive.
        await store.answer_interrupt(run.id, pending[0].id, "abort, this is hopeless")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        still_paused = await store.get_run(run.id)
        assert still_paused is not None
        assert still_paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]

        # The exact choice is the only way to cancel the run.
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        cancelled_run = await store.get_run(run.id)
        assert cancelled_run is not None
        assert cancelled_run.status is RunStatus.CANCELLED


async def test_gate_escalation_continue_re_enters_the_orchestrator(
    settings: Settings,
) -> None:
    """Continue at a gate escalation re-enters the orchestrator, unbriefed.

    No feedback is synthesized and no delegate is statically selected: the
    Continue round hands the same raw gate report back to the orchestrator,
    which relays its own brief. The failed-round count restarts from zero,
    so the next pause needs a full fresh batch of failures.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            gate=gate,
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
        assert [item.kind.value for item in pending] == ["escalation"]
        # The decision names its origin — the failing gate's stage label.
        assert pending[0].payload["origin"] == "checks"
        assert "fake failure" in (pending[0].body or "")

        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        # Every gate failure — including the Continue round — reached the
        # orchestrator raw; no gate report ever reached the implementer.
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 3
        assert all("fake failure" in report for report in reports)
        assert agent.sent_reports == [None, None, None, None]
        # The relay's decisions: TDD to the commit, then a fix round and a
        # commit per failure — the implementer's briefs are the delegate
        # decisions between them, never the commit decisions.
        assert [decision["role"] for decision in orchestrator.decisions] == [
            "tester",
            "implementer",
            "commit",
            "implementer",
            "commit",
            "implementer",
            "commit",
            "implementer",
            "commit",
        ]
        assert agent.sent_briefs == [
            orchestrator.decisions[1]["brief"],
            orchestrator.decisions[3]["brief"],
            orchestrator.decisions[5]["brief"],
            orchestrator.decisions[7]["brief"],
        ]
        # The count restarted: the second pause arrived only after a full
        # fresh batch of failures, not on the very next one.
        assert gate.calls["precommit"] == 4
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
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


async def test_an_escalation_note_reaches_the_orchestrator(
    settings: Settings,
) -> None:
    """The human may attach a note to an escalation's Continue.

    The note is recorded beside the choice and delivered to the
    orchestrator's next round — arriving like an answer, in the hub's own
    session — where it guides the re-delegation. It never crosses into a
    delegate's session, and it is spent once the orchestrator round
    consumes it.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=99)
    note = "Delegate this fix to the tester; the source is already right."

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            gate=gate,
        )
        run = await store.create_run(RunCreate(task="Carry a note"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        # Two failures reach the bound; the decision offers the note field.
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload.get("prompt") is True

        # The human continues, with a note.
        answered = await store.answer_interrupt(
            run.id, pending[0].id, "Continue", prompt=note
        )
        assert answered is not None
        assert answered.prompt == note
        assert answered.response == "Continue"

        rounds_before = len(orchestrator.sent_answers)
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        # The run escalated again (the gate keeps failing), and the note
        # reached exactly one orchestrator round — the one right after the
        # Continue — and no delegate ever saw it.
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        assert orchestrator.sent_answers.count(note) == 1
        assert orchestrator.sent_answers[rounds_before] == note
        assert all(answer is None for answer in agent.sent_answers)
        # The note is spent: the orchestrator round consumed it, and the
        # checkpoint carries no lingering answer.
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("answer") is None

        # The run can leave the loop the way it always could.
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED


async def test_implementation_reviewer_escalation_continue_reuses_the_rejection_relay(
    settings: Settings,
) -> None:
    """Continue at an implementation reviewer escalation re-enters the orchestrator.

    The rejection's sections are the failure feedback and the orchestrator
    decides which delegate re-runs — no static selection, no synthesized
    gate brief. The decision's phase events land under the agent review the
    rejections came from, and the feedback is spent once by the orchestrator
    before the implementation reviewer judges again.
    """
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    implementation_reviewer = FakeImplementationReviewerAgent(
        settings,
        script=[
            {"approved": False},  # below the threshold: the relay re-runs
            {"approved": False},  # at the threshold: the human decides
            {"approved": True},  # the Continue round passes the judgment
        ],
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            implementation_reviewer=implementation_reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        # The origin is the implementation reviewer, and no gate stage rides along — the
        # cockpit maps a stage to a gate, and this decision is not one.
        assert pending[0].payload["origin"] == "implementation_reviewer"
        assert "stage" not in pending[0].payload
        # The question carries the rejections' own feedback sections.
        assert "rejected the change 2 time(s)" in (pending[0].body or "")
        assert "Cover the report module's error behavior" in (pending[0].body or "")

        await store.answer_interrupt(run.id, pending[0].id, "Continue")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        # Two orchestration rounds saw the rejection feedback — one below
        # the threshold, one after Continue — and chose the implementer each
        # time. Delegates only saw the relayed briefs.
        feedback = [
            section for section in orchestrator.sent_feedback if section is not None
        ]
        assert len(feedback) == 2
        assert all(
            "Cover the report module's error behavior" in section
            for section in feedback
        )
        assert [decision["role"] for decision in orchestrator.decisions] == [
            "tester",
            "implementer",
            "commit",
            "implementer",
            "commit",
            "implementer",
            "commit",
        ]
        assert agent.sent_feedback == [None, None, None]
        assert agent.sent_briefs == [
            orchestrator.decisions[1]["brief"],
            orchestrator.decisions[3]["brief"],
            orchestrator.decisions[5]["brief"],
        ]
        # The decision is its own phase — never the agent review's, never a
        # gate's — and its events name the origin.
        events = await store.list_events(run.id)
        decisions = [
            event for event in events if event.message == "Waiting for a decision"
        ]
        assert decisions
        assert all(
            event.data.get("phase") == "escalation"
            and event.data.get("origin") == "implementation_reviewer"
            for event in decisions
        )
        continued = [
            event
            for event in events
            if event.message == "Continuing"
        ]
        assert continued
        assert all(event.data.get("decision") == "Continue" for event in continued)


async def test_implementation_reviewer_escalation_cancel_cancels_the_run(settings: Settings) -> None:
    """Cancel at an implementation reviewer escalation ends the run like a gate's does.

    The same destructive choice, the same session sweep, the same
    cancelled-at-escalation record — whatever the loop that reached the
    threshold, the run keeps its Resume-verifications option.
    """
    settings.attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, implementation_reviewer=implementation_reviewer
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "implementation_reviewer"

        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert cancelled.error == "cancelled by user"
        assert agent.closed_runs == [run.id]
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        # The Resume-verifications option survives an implementation reviewer origin too.
        assert await store.escalation_cancel_eligible(run.id) is True


async def test_verification_resume_implementation_reviewer_rejection_escalates_immediately(
    settings: Settings,
) -> None:
    """An implementation reviewer rejection after verification resume escalates directly.

    The resume re-runs verification only — rebase, both gates, the
    judgment — with the failed-round count kept, so a rejection that
    arrives without any agent round is the run's next failed round past
    the threshold: it lands on the implementation reviewer's own escalation at once.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)  # fail once -> escalate
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate, implementation_reviewer=implementation_reviewer
        )
        run = await store.create_run(RunCreate(task="Resume past a rejection"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        # The gate failed once (threshold 1): pause, then cancel.
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "checks"
        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        assert (await store.get_run(run.id)).status is RunStatus.CANCELLED

        # The base may have been fixed since: the gates pass now, but the
        # kept count means the implementation reviewer's rejection is past the threshold
        # — and no agent round runs before the decision.
        gate.fail_times = 0
        opens_before = len(agent.sent_runs)
        await store.requeue_for_verification(run.id)
        queued = await store.claim_next()
        assert queued is not None
        assert queued.resume_verify is True
        await runner.execute(queued)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        assert len(agent.sent_runs) == opens_before
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        # The new decision names the loop that failed this time.
        assert pending[0].payload["origin"] == "implementation_reviewer"
        assert "stage" not in pending[0].payload


async def test_one_rejection_below_the_threshold_never_asks(settings: Settings) -> None:
    """A single rejection below the threshold relays without the human.

    The implementation reviewer's rejection counts as a failed round, but the threshold
    is what bounds the loop: below it the relay re-runs at once and no
    decision interrupt is ever created.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, implementation_reviewer=implementation_reviewer
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

    finished = await store.get_run(run.id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert all(
        item.kind is not InterruptKind.ESCALATION
        for item in await store.list_interrupts(run.id)
    )


async def test_failed_run_closes_the_session(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class ExplodingAgent(FakeAgent):
        async def send(self, *args, **kwargs):  # noqa: ARG002
            return AgentFailure(status="error", agent=AgentRole.IMPLEMENTER, error="the model exploded")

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
        assert agent.closed_runs == [run.id]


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
        assert agent.closed_runs == [run.id]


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

        async def send(self, *args, **kwargs):  # noqa: ARG002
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
        assert agent.closed_runs == [run.id]
        # The sweep followed: whatever instance the run opened, opened but
        # never checkpointed, is gone with the run.
        assert agent.closed_runs == [run.id]
        messages = [event.message for event in await store.list_events(run.id)]
        assert "Cancellation requested; stopping run" in messages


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
        assert agent.closed_runs == [run.id]


# ── the gate's rebase onto the latest selected base ─────────────────────────


class _QualityGate:
    """A scripted quality gate: one outcome per round, then passing."""

    def __init__(self, order: list[str], outcomes: list[QualityOutcome] | None = None) -> None:
        self.order = order
        self.outcomes = list(outcomes or [])

    async def run(self, workspace, *, run_id, emit) -> QualityOutcome:  # noqa: ARG002
        self.order.append("quality")
        return self.outcomes.pop(0) if self.outcomes else QualityOutcome([])


@pytest.mark.parametrize(
    ("checks", "expected"),
    [
        ([], ["rebase", "quality"]),
        (
            [
                CheckSpec(name="static", command="make lint"),
                CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
            ],
            ["rebase", "gate:precommit", "quality", "gate:prepush"],
        ),
    ],
    ids=["no-checks", "both-stages"],
)
async def test_quality_runs_after_the_rebase_and_before_tests(
    settings: Settings, checks: list, expected: list
) -> None:
    settings.checks = checks
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(
        settings,
        store,
        FakeAgent(settings, ask=False),
        gate,
        quality_gate=_QualityGate(provider.order),
    )

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert provider.order == expected
    assert _gate_events(await store.list_events(run_id), "quality")


def _quality_finding(file: str, marker: str, line: int = 1) -> Finding:
    return Finding(
        analyzer="lizard",
        rule="complexity",
        file=file,
        line=line,
        code=f"def {marker}(value):",
        measured=11,
        required=10,
        fix="Split the function.",
    )


async def _quality_report(settings: Settings, store: Store, run_id: str) -> httpx.Response:
    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.accounts = Accounts(settings, store)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(f"/api/runs/{run_id}/quality-report")


async def test_quality_findings_are_relayed_in_sections_by_role(settings: Settings) -> None:
    findings = [
        _quality_finding("tests/test_greeting.py", "in_first_test"),
        _quality_finding("src/demo/greeting.py", "in_first_source"),
        _quality_finding("tests/test_other.py", "in_second_test"),
        _quality_finding("src/demo/other.py", "in_second_source"),
    ]
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)

    await _drive(
        settings,
        store,
        agent,
        FakeGate(settings),
        orchestrator=orchestrator,
        quality_gate=_QualityGate([], [QualityOutcome(findings)]),
    )

    (report,) = [report for report in orchestrator.sent_reports if report]
    titles = ("Findings for the tester", "Findings for the implementer")
    starts = {title: report.index(title) for title in titles}
    tester, implementer = (
        report[start : min((s for s in starts.values() if s > start), default=len(report))]
        for start in starts.values()
    )
    for text in ("tests/test_greeting.py", "tests/test_other.py"):
        assert text in tester
        assert text not in implementer
    for text in ("src/demo/greeting.py", "src/demo/other.py"):
        assert text in implementer
        assert text not in tester
    # Flagged code must not cross the views either.
    assert "_source" not in tester
    assert "_test(" not in implementer
    assert not any(agent.sent_reports)


async def test_a_failed_quality_gate_is_counted_and_escalates_at_the_limit(
    settings: Settings,
) -> None:
    failed = QualityOutcome([_quality_finding("app.py", "too_complex")])
    order: list[str] = []
    orchestrator = FakeOrchestratorAgent(settings)
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    run_id = await _drive(
        settings,
        store,
        FakeAgent(settings, ask=False),
        FakeGate(settings),
        orchestrator=orchestrator,
        quality_gate=_QualityGate(order, [failed, failed]),
    )

    assert order == ["quality", "quality"]
    reports = [report for report in orchestrator.sent_reports if report]
    assert len(reports) == 1
    assert "too_complex" in reports[0]
    (pending,) = await store.list_interrupts(run_id, InterruptStatus.PENDING)
    assert pending.kind is InterruptKind.ESCALATION
    assert pending.payload["choices"] == ["Continue", "Cancel"]
    assert pending.payload["destructive"] == ["Cancel"]
    assert "too_complex" in (pending.body or "")


async def test_quality_and_checks_share_the_attempt_counter(settings: Settings) -> None:
    failed = QualityOutcome([_quality_finding("app.py", "too_complex")])
    order: list[str] = []
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    run_id = await _drive(
        settings,
        store,
        FakeAgent(settings, ask=False),
        FakeGate(settings, fail_times=1),
        quality_gate=_QualityGate(order, [failed, failed]),
    )

    # One failed check plus one failed quality round is the limit of two.
    assert order == ["quality"]
    (pending,) = await store.list_interrupts(run_id, InterruptStatus.PENDING)
    assert pending.kind is InterruptKind.ESCALATION


async def test_a_passing_quality_gate_reaches_tests_and_counts_nothing(
    settings: Settings,
) -> None:
    order: list[str] = []
    settings.checks = [
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")
    ]
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    # The one failed test round stays below the limit only if passes are free.
    run_id = await _drive(
        settings,
        store,
        FakeAgent(settings, ask=False),
        RecordingGate(settings, order, fail_stages={"prepush": 1}),
        quality_gate=_QualityGate(order),
    )

    assert order == ["quality", "gate:prepush", "quality", "gate:prepush"]
    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_verification_resume_runs_quality_before_tests(settings: Settings) -> None:
    order: list[str] = []
    quality = _QualityGate(order, [QualityOutcome([_quality_finding("app.py", "too_complex")])])
    agent = FakeAgent(settings, ask=False)
    settings.checks = [
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")
    ]
    settings.attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            EventRecorder(store, EventBus()),
            agent,
            checkpointer,
            gate=RecordingGate(settings, order),
            quality_gate=quality,
        )
        run = await store.create_run(RunCreate(task="Resume the quality gate"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        assert await _answer(store, runner, run.id, "Cancel") is RunStatus.CANCELLED

        order.clear()
        rounds_before = len(agent.sent_runs)
        events_before = len(await store.list_events(run.id))
        await store.requeue_for_verification(run.id)
        queued = await store.claim_next()
        assert queued is not None
        assert queued.resume_verify is True
        await runner.execute(queued)

    assert order == ["quality", "gate:prepush"]
    assert len(agent.sent_runs) == rounds_before
    resumed_events = (await store.list_events(run.id))[events_before:]
    assert _gate_events(resumed_events, "quality")
    finished = await store.get_run(run.id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED


async def test_the_complete_quality_report_is_kept_and_downloadable(
    settings: Settings,
) -> None:
    failed = QualityOutcome(
        [_quality_finding("app.py", f"marker_{i}_", line=i + 1) for i in range(2000)]
    )
    # The fixture is only meaningful if the bounded report really omits some.
    assert not all(f"marker_{i}_" in failed.report for i in range(2000))
    settings.attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            EventRecorder(store, EventBus()),
            FakeAgent(settings, ask=False),
            checkpointer,
            quality_gate=_QualityGate([], [failed]),
        )
        run = await store.create_run(RunCreate(task="Keep the report"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        after_failure = await _quality_report(settings, store, run.id)
        assert await _answer(store, runner, run.id, "Continue") is RunStatus.SUCCEEDED

    after_pass = await _quality_report(settings, store, run.id)
    for response in (after_failure, after_pass):
        assert response.status_code == 200
        assert all(f"marker_{i}_" in response.text for i in range(2000))


async def test_a_run_without_a_quality_report_answers_404(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    run = await store.create_run(RunCreate(task="Never gated"))

    response = await _quality_report(settings, store, run.id)

    assert response.status_code == 404


async def test_a_quality_gate_that_cannot_run_asks_the_user_uncounted(
    settings: Settings,
) -> None:
    broken = QualityOutcome([], unavailable=True, error="analyzer crashed")
    gate = _QualityGate([], [broken, broken])
    orchestrator = FakeOrchestratorAgent(settings)
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            EventRecorder(store, EventBus()),
            FakeAgent(settings, ask=False),
            checkpointer,
            orchestrator=orchestrator,
            quality_gate=gate,
        )
        run = await store.create_run(RunCreate(task="Add a helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        (pending,) = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert pending.kind.value == "escalation"
        assert pending.payload["origin"] == "unavailable"
        assert "analyzer crashed" in (pending.body or "")
        state = await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        assert not state.values.get("attempts")

        assert await _answer(store, runner, run.id, "Try again") is RunStatus.NEEDS_INPUT
        assert await _answer(store, runner, run.id, "Try again") is RunStatus.SUCCEEDED
        state = await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        assert not state.values.get("attempts")
        assert not any(orchestrator.sent_reports)


async def test_rebase_runs_before_both_gates_on_every_round(
    settings: Settings,
) -> None:
    """Fetch/rebase once per round, then run checks and tests in order.

    The single post-commit move lands before `GateRunner.run` on every round,
    including fix rounds: both gates judge the same rebased commit, and no
    check ever runs while a move is unfinished.
    """
    settings.checks = [
        CheckSpec(name="static", command="make lint"),
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
    ]
    settings.attempts = 3  # authorize both failed gate rounds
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
    """A conflict is delegated by the orchestrator, then checks run.

    The move onto the latest base stops with conflicts inside the fix round;
    the raw conflict report goes only to the orchestrator, which relays a
    brief to the implementer. The same implementer session resolves the marked
    files in its view, and the continued rebase must land before the checks
    judge anything. No human is asked anything on the way.
    """
    settings.checks = [
        CheckSpec(name="static", command="make lint"),
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
    ]
    settings.attempts = 3  # one gate failure + one conflict round must stay below the bound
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
    orchestrator = FakeOrchestratorAgent(settings)
    gate = RecordingGate(settings, provider.order, fail_stages={"precommit": 1})

    run_id = await _drive(settings, store, agent, gate, orchestrator=orchestrator)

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
    # The conflict went through the orchestrator's session exactly once;
    # the implementer got only the orchestrator's brief.
    conflicts = [report for report in orchestrator.sent_conflicts if report]
    assert len(conflicts) == 1
    assert conflicts[0].conflicts == ["README.md"]
    assert conflicts[0].base_branch == "main"
    assert [report for report in agent.sent_conflicts if report] == []
    assert agent.sent_briefs[-1] == orchestrator.decisions[-1]["brief"]
    # The session was reattached for the conflict round, on top of the two
    # code rounds (initial + fix).
    assert agent.sent_runs == [run_id, run_id, run_id]
    # The marked file was resolved in place: markers gone, both sides kept.
    readme = (settings.workspaces_dir / run_id / "README.md").read_text(encoding="utf-8")
    assert "<<<<<<<" not in readme
    assert "The agent's line." in readme
    assert "The upstream line." in readme
    # Conflicts produce no human interrupt — the run simply finished.
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    messages = [event.message or "" for event in await store.list_events(run_id)]
    stopped = re.compile(
        r"Rebase onto \S+ stopped with 1 conflict\(s\); "
        r"delegating resolution \(attempt \d of 3\)"
    )
    assert any(stopped.fullmatch(message) for message in messages)
    assert "Resolved rebase conflicts" in messages
    assert "Already on latest base" in messages
    assert not any("conflicts were resolved" in message for message in messages)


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
    orchestrator = FakeOrchestratorAgent(settings)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate, orchestrator=orchestrator)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert provider.order == ["rebase", "continue", "gate:prepush"]
    conflicts = [report for report in orchestrator.sent_conflicts if report]
    assert len(conflicts) == 1
    assert conflicts[0].conflicts == ["README.md"]
    assert [report for report in agent.sent_conflicts if report] == []
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_a_resolved_conflict_uses_one_attempt_on_the_shared_counter(
    settings: Settings,
) -> None:
    """A conflict spends one attempt; one gate failure plus one conflict stays below 3."""
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 3
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=1)

    run_id = await _drive(settings, store, agent, gate, orchestrator=orchestrator)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert [report for report in orchestrator.sent_conflicts if report] != []
    assert [report for report in agent.sent_conflicts if report] == []
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_unresolved_rebase_conflicts_escalate(
    settings: Settings,
) -> None:
    """A rebase that stays conflicted after `attempts` asks the human.

    Conflicts count on the shared attempt counter: the first conflict is
    delegated once, and when the continued rebase still conflicts on the
    second attempt the run escalates with a `conflicts` origin instead of
    failing outright or looping forever. No check ever runs against the
    half-moved workspace, and neither delegate sees a conflict report.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    provider.continues = [_UNRESOLVED]
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate, orchestrator=orchestrator)

    paused = await store.get_run(run_id)
    assert paused is not None
    assert paused.status is RunStatus.NEEDS_INPUT
    pending = await store.list_interrupts(run_id, InterruptStatus.PENDING)
    assert len(pending) == 1
    assert pending[0].kind.value == "escalation"
    assert pending[0].payload["origin"] == "conflicts"
    assert "Rebase conflicts keep recurring" in (pending[0].title or "")
    assert "2 attempt(s)" in (pending[0].body or "")
    assert "README.md" in (pending[0].body or "")
    assert "whole conflict hunk" in (pending[0].body or "")
    conflicts = [report for report in orchestrator.sent_conflicts if report]
    assert len(conflicts) == 1
    assert [report for report in agent.sent_conflicts if report] == []
    assert provider.order == ["rebase", "continue"]
    assert "gate:precommit" not in provider.order

    await store.answer_interrupt(run_id, pending[0].id, "Cancel")
    resumed = await store.claim_next()
    assert resumed is not None
    async with AsyncSqliteSaver.from_conn_string(
        str(settings.checkpoints_db)
    ) as checkpointer:
        runner = GraphRunner(
            settings, store, EventRecorder(store, EventBus()),
            agent, checkpointer, gate=gate, orchestrator=orchestrator,
        )
        await runner.execute(resumed)
    ended = await store.get_run(run_id)
    assert ended is not None
    assert ended.status is RunStatus.CANCELLED
    assert agent.closed_runs == [run_id]


async def test_rebase_conflict_orchestrator_question_returns_to_orchestrator(
    settings: Settings,
) -> None:
    """A question about unclear conflict delegation pauses through clarify.

    The human is asked only when the orchestrator cannot decide which
    delegate should resolve the conflict; the answer returns to the
    orchestrator's own session, and no delegate sees the question, the
    answer, or the raw conflict report.
    """
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]

    class QuestioningOrchestrator(FakeOrchestratorAgent):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.asked = False

        async def send(self, **kwargs):
            request = kwargs["request"]
            if request.conflict_report and not self.asked:
                self.asked = True
                return AgentQuestion(
                    agent=AgentRole.ORCHESTRATOR,
                    question="Which agent should resolve the rebase conflict?",
                )
            return await super().send(**kwargs)

    orchestrator = QuestioningOrchestrator(settings)
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)
    answer = "The implementer resolves the source conflict"

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            EventRecorder(store, EventBus()),
            agent,
            checkpointer,
            orchestrator=orchestrator,
            gate=gate,
        )
        run = await store.create_run(RunCreate(task="Add a scripted helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].kind.value == "clarify"
        assert pending[0].payload["agent"] == "orchestrator"
        assert pending[0].payload["return_to"] == "orchestrator"
        assert "Which agent should resolve" in (pending[0].body or "")

        await store.answer_interrupt(run.id, pending[0].id, answer)
        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert provider.order == ["rebase", "continue", "gate:precommit"]
        assert [report for report in agent.sent_conflicts if report] == []
        assert [report for report in orchestrator.sent_conflicts if report]
        assert agent.sent_answers == [None, None]
        assert orchestrator.sent_answers.count(answer) == 1


async def test_mixed_rebase_conflicts_go_to_both_delegates_in_sequence(
    settings: Settings,
) -> None:
    """A conflict spanning both views is delegated to the tester, then the
    implementer, before the rebase continues and the gates run."""

    def _mixed_conflict(workspace: Path) -> RebaseResult:
        (workspace / "README.md").write_text(
            "The demo repository.\n"
            "<<<<<<< HEAD\n"
            "The agent's line.\n"
            "=======\n"
            "The upstream line.\n"
            ">>>>>>> origin/main\n",
            encoding="utf-8",
        )
        test = workspace / "tests" / "test_greeting.py"
        test.write_text(
            "from demo.greeting import greet\n"
            "<<<<<<< HEAD\n"
            'assert greet("factory") == "Hello, factory!"\n'
            "=======\n"
            'assert greet("factory") == "Hello, upstream!"\n'
            ">>>>>>> origin/main\n",
            encoding="utf-8",
        )
        return RebaseResult(
            status="conflict",
            base_branch="main",
            conflicts=["README.md", "tests/test_greeting.py"],
            output="both source and test paths conflict",
        )

    def _source_conflict(workspace: Path) -> RebaseResult:  # noqa: ARG001
        return _UNRESOLVED

    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 3  # two sequential conflict delegations
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_mixed_conflict]
    provider.continues = [_source_conflict, RebaseResult(status="complete", base_branch="main")]
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(
        settings, store, agent, gate,
        orchestrator=orchestrator, tester=tester,
    )

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert provider.order == ["rebase", "continue", "continue", "gate:precommit"]
    conflict_decisions = [
        decision for decision, conflict in zip(orchestrator.decisions, orchestrator.sent_conflicts, strict=False)
        if conflict is not None
    ]
    assert [decision["role"] for decision in conflict_decisions] == ["tester", "implementer"]
    assert tester.sent_runs == [run_id, run_id]
    assert agent.sent_runs == [run_id, run_id]
    assert [report for report in tester.sent_conflicts if report] == []
    assert [report for report in agent.sent_conflicts if report] == []
    readme = (settings.workspaces_dir / run_id / "README.md").read_text(encoding="utf-8")
    test = (settings.workspaces_dir / run_id / "tests" / "test_greeting.py").read_text(
        encoding="utf-8"
    )
    assert "<<<<<<<" not in readme and "<<<<<<<" not in test
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_rebase_failure_fails_the_run(settings: Settings) -> None:
    """A move that cannot even start (fetch, missing base) fails clearly."""

    def _failing(workspace: Path) -> RebaseResult:  # noqa: ARG001
        raise GitError("the base branch 'gone' does not exist on the upstream mirror")

    settings.checks = [CheckSpec(name="static", command="make lint")]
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
    assert agent.closed_runs == [run_id]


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

    settings.checks = [CheckSpec(name="static", command="make lint")]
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
    prepare = next(
        event
        for event in events
        if event.type == "phase.finished" and event.data.get("phase") == "prepare"
    )
    old_base = prepare.data["base_sha"]
    assert finished.base_sha != old_base
    messages = [event.message or "" for event in events]
    assert "Rebased onto latest base" in messages
    assert not any("The base moved" in message for message in messages)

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
    committed = next(
        event
        for event in events
        if event.type == "phase.finished" and event.data.get("phase") == "commit"
    )
    stale = committed.data["commit_sha"]

    # The recorded commit follows the rewritten head, and the base follows
    # the upstream tip the run was moved onto.
    assert finished.commit_sha == provider.saw["head"]
    assert finished.commit_sha != stale
    assert finished.base_sha == provider.saw["base"]
    messages = [event.message or "" for event in events]
    assert not any("rewrote the run commit" in message for message in messages)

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


class _DockerDownGate:
    """A gate that Docker cannot run until someone repairs it."""

    repaired = False

    async def run(self, workspace, checks, *, run_id, emit, setup_command="") -> GateOutcome:  # noqa: ARG002
        if not self.repaired:
            failure = CheckResult("docker", "docker", passed=False, output="no daemon")
            return GateOutcome([failure], unavailable=True)
        return GateOutcome([CheckResult(c.name, c.command, passed=True, output="") for c in checks])


async def _until_paused(settings: Settings, gate, orchestrator, checkpointer):
    settings.checks = [CheckSpec(name="static", command="make lint")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    runner = GraphRunner(
        settings,
        store,
        EventRecorder(store, EventBus()),
        FakeAgent(settings, ask=False),
        checkpointer,
        orchestrator=orchestrator,
        gate=gate,
    )
    run = await store.create_run(RunCreate(task="Add a helper"))
    claimed = await store.claim_next()
    assert claimed is not None
    await runner.execute(claimed)
    return store, runner, run.id


async def _answer(store: Store, runner: GraphRunner, run_id: str, choice: str) -> RunStatus:
    pending = await store.list_interrupts(run_id, InterruptStatus.PENDING)
    await store.answer_interrupt(run_id, pending[0].id, choice)
    resumed = await store.claim_next()
    assert resumed is not None
    await runner.execute(resumed)
    run = await store.get_run(run_id)
    assert run is not None
    return run.status


async def test_checks_docker_cannot_run_ask_the_user_not_the_agents(settings: Settings) -> None:
    gate = _DockerDownGate()
    orchestrator = FakeOrchestratorAgent(settings)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        store, runner, run_id = await _until_paused(settings, gate, orchestrator, checkpointer)

        (pending,) = await store.list_interrupts(run_id, InterruptStatus.PENDING)
        assert pending.kind.value == "escalation"
        assert pending.payload["origin"] == "unavailable"
        assert pending.payload["choices"] == ["Try again", "Cancel"]
        assert "no daemon" in (pending.body or "")
        state = await runner.graph.aget_state({"configurable": {"thread_id": run_id}})
        assert not state.values.get("attempts")

        assert await _answer(store, runner, run_id, "Try again") is RunStatus.NEEDS_INPUT
        gate.repaired = True
        assert await _answer(store, runner, run_id, "Try again") is RunStatus.SUCCEEDED
        assert not any(orchestrator.sent_reports)


# ── the implementation reviewer's verdict between the gates and publication ────────────────


def _phase_order(events) -> list[str]:
    """The run's phases in the order their rounds started."""
    return [
        event.data.get("phase") for event in events if event.type == "phase.started"
    ]


async def test_implementation_reviewer_approval_gates_publication(settings: Settings) -> None:
    """The implementation reviewer's approval is what publishes.

    Once both gates pass, the read-only implementation reviewer judges the run's diff
    against the authoritative prompt — alone, with no brief or gate report
    in its session — and its approval is what moves the run on to
    publication and the merge. Its round carries the full view: the
    fixture's own test file is in the context, tests included, exactly as
    the gates judged them.
    """
    settings.repo_connector = "pr-fixture"
    settings.pr_review = False  # the merge leg runs without the human pause
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, implementation_reviewer=implementation_reviewer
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

        # The verdict sits between the gates and publication: the implementation reviewer
        # judged exactly once, after `tests` and before `publish`.
        order = _phase_order(await store.list_events(run.id))
        assert order.index("implementation_reviewer") == order.index("tests") + 1
        assert order.index("publish") == order.index("implementation_reviewer") + 1
        assert "merge" in order

        # The judged round carried the authoritative prompt, the run's diff,
        # and the full view — no brief, gate report, or rejection feedback.
        assert implementation_reviewer.sent_tasks == ["Add a health check endpoint"]
        assert implementation_reviewer.sent_briefs == [None]
        assert "factory_report.py" in (implementation_reviewer.sent_diffs[0] or "")
        assert "tests/test_greeting.py" in implementation_reviewer.sent_views[0]
        # The graph owns the implementation reviewer's session cleanup on success, like
        # every role's.
        assert agent.closed_runs == [run.id]


async def test_an_implementer_rejection_routes_through_the_orchestrator(
    settings: Settings,
) -> None:
    """A rejection addressed to the implementer re-enters via orchestrator.

    The implementation reviewer's sections go only to the orchestrator, which relays a
    brief to the implementer: the tester gets no second round, the
    implementer's session gets the brief (never the feedback sections), and
    the amended single commit is rebased and both gates re-run before the
    implementation reviewer judges again and approves. The rejection counted as one failed
    round on the gates' own counter.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(
        settings,
        script=[
            {
                "approved": False,
                "feedback": {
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
            orchestrator=orchestrator,
            tester=tester,
            implementation_reviewer=implementation_reviewer,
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
        first = order.index("implementation_reviewer")
        assert order[: first + 1] == [
            "prepare",
            "orchestrator",
            "tester",
            "orchestrator",
            "implementer",
            "orchestrator",
            "commit",
            "rebase",
            "checks",
            "quality",
            "tests",
            "implementation_reviewer",
        ]
        # The relay went through the orchestrator to the implementer's node,
        # and the amended commit moved through rebase and both gates before
        # the second judgment.
        assert order[first + 1 : first + 9] == [
            "orchestrator",
            "implementer",
            "orchestrator",
            "commit",
            "rebase",
            "checks",
            "quality",
            "tests",
        ]
        assert order.count("implementation_reviewer") == 2

        # The rejection event names the sections; the orchestrator alone
        # received them, and chose the implementer with its own brief.
        rejected = [
            event
            for event in events
            if event.type == "phase.finished"
            and event.data.get("phase") == "implementation_reviewer"
            and event.data.get("approved") is False
        ]
        assert rejected[0].data["feedback"]["implementer"] == (
            "Cover the report module's error behavior in the change."
        )
        assert len([s for s in orchestrator.sent_feedback if s]) == 1
        assert orchestrator.decisions[-2]["role"] == "implementer"
        assert orchestrator.decisions[-1]["role"] == "commit"
        assert tester.sent_feedback == [None]
        assert agent.sent_feedback == [None, None]
        assert agent.sent_briefs[-1] == orchestrator.decisions[-2]["brief"]

        # The rejection counted as one failed round; the approval spent the
        # feedback and brief, and nothing after it failed a gate.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["attempts"] == 1
        assert values["review_approved"] is True
        assert values["review_feedback"] is None
        assert values["brief"] is None
        assert values["delegate"] is None
        # The fix cycle's commit decision reset the delegate counters even
        # though the round counter kept its rejection: two implementer
        # rounds ran, but the counter reads zero since the commit.
        assert values["tester_rounds"] == 0
        assert values["implementer_rounds"] == 0


async def test_a_tester_rejection_routes_through_the_orchestrator(
    settings: Settings,
) -> None:
    """A rejection addressed to the tester runs tester → orchestrator → code.

    The tester's section is actionable and the implementer's is `none`:
    the orchestrator delegates to the tester with its own brief, then
    delegates to the implementer with a fresh brief once the tests change.
    The implementation reviewer's feedback never crosses into a delegate's session.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(
        settings,
        script=[
            {
                "approved": False,
                "feedback": {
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
            orchestrator=orchestrator,
            tester=tester,
            implementation_reviewer=implementation_reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        order = _phase_order(await store.list_events(run.id))
        first = order.index("implementation_reviewer")
        assert order[first + 1 : first + 5] == [
            "orchestrator",
            "tester",
            "orchestrator",
            "implementer",
        ]
        assert [decision["role"] for decision in orchestrator.decisions[-3:]] == [
            "tester",
            "implementer",
            "commit",
        ]
        assert tester.sent_briefs[-1] == orchestrator.decisions[-3]["brief"]
        assert agent.sent_briefs[-1] == orchestrator.decisions[-2]["brief"]
        assert tester.sent_feedback == [None, None]
        assert agent.sent_feedback == [None, None]


async def test_an_unclear_rejection_asks_the_human_then_delegates(
    settings: Settings,
) -> None:
    """A rejection whose delegation is unclear pauses through clarify.

    The orchestrator asks the human which delegate should answer the
    rejection; the answer returns to `orchestrator`, and the human's answer
    never reaches the delegate — only the orchestrator's brief does.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)

    class QuestioningOnRejection(FakeOrchestratorAgent):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.asked = False

        async def send(self, **kwargs):
            request = kwargs["request"]
            if request.review_feedback and not request.answer and not self.asked:
                self.asked = True
                return AgentQuestion(
                    agent=AgentRole.ORCHESTRATOR,
                    question="Which agent should answer the rejection?",
                )
            return await super().send(**kwargs)

    orchestrator = QuestioningOnRejection(settings)
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])
    answer = "Have the implementer address it"

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            orchestrator=orchestrator,
            implementation_reviewer=implementation_reviewer,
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
        assert pending[0].payload["agent"] == "orchestrator"
        assert pending[0].payload["return_to"] == "orchestrator"

        await store.answer_interrupt(run.id, pending[0].id, answer)
        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert orchestrator.decisions[-2]["role"] == "implementer"
        assert orchestrator.decisions[-1]["role"] == "commit"
        assert agent.sent_answers == [None, None]
        assert agent.sent_feedback == [None, None]
        assert agent.sent_briefs[-1] == orchestrator.decisions[-2]["brief"]
        order = _phase_order(await store.list_events(run.id))
        first = order.index("implementation_reviewer")
        assert order[first + 1 : first + 5] == [
            "orchestrator",
            "clarify",
            "clarify",
            "orchestrator",
        ]


async def test_a_rejection_without_content_escalates_instead_of_failing(
    settings: Settings,
) -> None:
    """A rejection that names nothing to change is never routed.

    The rejection validates whole, like the orchestrator's decision: an
    all-`none` rejection is a loop without content, and a missing section
    is a feedback shape the relay cannot route. Both get one correction
    round in the implementation reviewer's session, then escalate to the human rather than
    failing the run or looping without content.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        # The all-`none` rejection: no agent is owed a round, so there is
        # nothing to amend and nothing to re-run.
        blank = FakeImplementationReviewerAgent(
            settings,
            script=[
                {
                    "approved": False,
                    "feedback": {
                        "tester": "none",
                        "implementer": "none",
                    },
                }
            ]
            * 2,
        )
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            implementation_reviewer=blank,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        parked = await store.get_run(run.id)
        assert parked is not None
        assert parked.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "protocol_breach"
        assert "at least one feedback section must be actionable" in (pending[0].body or "")
        assert len(blank.sent_answers) == 2
        # The correction rides its own inbox section (ADR 0033), never the
        # human's answer channel.
        assert len(blank.sent_corrections) == 2
        assert "at least one feedback section must be actionable" in (blank.sent_corrections[1] or "")
        assert blank.sent_corrections[0] is None
        order = _phase_order(await store.list_events(run.id))
        assert order[-1] == "escalation"

        # The missing-section rejection: the feedback shape the relay
        # cannot route escalates the same way, naming the section.
        lopsided = FakeImplementationReviewerAgent(
            settings,
            script=[
                {
                    "approved": False,
                    "feedback": {"implementer": "Fix the summary's wording."},
                }
            ]
            * 2,
        )
        second_runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            implementation_reviewer=lopsided,
        )
        second = await store.create_run(RunCreate(task="Add a report"))
        claimed = await store.claim_next()
        assert claimed is not None
        assert claimed.id == second.id
        await second_runner.execute(claimed)

        parked_again = await store.get_run(second.id)
        assert parked_again is not None
        assert parked_again.status is RunStatus.NEEDS_INPUT
        pending_again = await store.list_interrupts(second.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending_again] == ["escalation"]
        assert pending_again[0].payload["origin"] == "protocol_breach"
        assert "'tester' and an 'implementer' section" in (pending_again[0].body or "")
        assert "none" in (pending_again[0].body or "")


async def test_a_verdict_without_its_shape_escalates_instead_of_failing(
    settings: Settings,
) -> None:
    """A done round without the protocol's verdict never fails the run.

    The verdict is binary and shaped: a round that ends done but carries
    no `approved` boolean is a result-protocol breach, corrected once in
    the implementation reviewer's session and then handed to the human rather than
    guessing what the implementation reviewer meant.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class VerdictlessReviewer(FakeImplementationReviewerAgent):
        """An implementation reviewer whose round ends without the protocol's verdict."""

        async def send(self, *, request, emit):  # noqa: ARG002
            inp = request.for_role(self.agent)
            self.sent_answers.append(inp.answer)
            self.sent_corrections.append(inp.correction)
            return malformed_result(
                {"agent": "implementation_reviewer"}, agent=AgentRole.IMPLEMENTATION_REVIEWER, summary="I read the change."
            )

    implementation_reviewer = VerdictlessReviewer(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            implementation_reviewer=implementation_reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        parked = await store.get_run(run.id)
        assert parked is not None
        assert parked.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "protocol_breach"
        assert "no usable verdict" in (pending[0].body or "")
        assert len(implementation_reviewer.sent_answers) == 2
        # The correction rides its own inbox section, never the answer.
        assert len(implementation_reviewer.sent_corrections) == 2
        assert "no usable verdict" in (implementation_reviewer.sent_corrections[1] or "")
        assert implementation_reviewer.sent_corrections[0] is None


async def test_a_correction_round_repairs_a_breach_in_session(
    settings: Settings,
) -> None:
    """One malformed round is corrected in the same session, not escalated.

    The correction carries the exact contract violation into the
    orchestrator's next inbox, as its own section; the role keeps its
    session and its round's original input, and a valid decision on the
    second send routes the run exactly as if the first line had been
    well-formed. No escalation, nothing counted.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class FlakyOrchestrator(FakeOrchestratorAgent):
        """A relay whose first line is unshaped and whose second is valid."""

        async def send(
            self, *, request, emit
        ):
            result = await super().send(request=request, emit=emit)
            if len(self.sent_answers) == 1:
                return malformed_result(
                    {"role": "implementer"}, agent=self.agent, summary="Delegated the round"
                )
            return result

    orchestrator = FlakyOrchestrator(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            orchestrator=orchestrator,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        # The correction answered the breach: no interrupt exists, the run
        # ran on through the whole relay chain, and the first round's task
        # context reached the correction round.
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        assert orchestrator.sent_answers[0] is None
        assert "no usable delegate decision" in (orchestrator.sent_corrections[1] or "")
        assert orchestrator.sent_corrections[0] is None
        assert orchestrator.sent_tasks[0] == orchestrator.sent_tasks[1]
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("protocol_breach") is None
        order = _phase_order(await store.list_events(run.id))
        assert "escalation" not in order
        assert order[0] == "prepare"


async def test_a_protocol_breach_escalation_continue_is_surgical(
    settings: Settings,
) -> None:
    """A protocol-breach Continue returns to the breaching role, not the hub.

    The human's choice clears only the breach flag and keeps every count;
    the optional note is delivered to the breaching role's next round, and
    a role that breaches again re-escalates with nothing counted. Cancel
    ends the run as cancelled, never failed.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class VerdictlessReviewer(FakeImplementationReviewerAgent):
        """An implementation reviewer that never produces the protocol's verdict."""

        async def send(self, *, request, emit):  # noqa: ARG002
            inp = request.for_role(self.agent)
            self.sent_answers.append(inp.answer)
            self.sent_corrections.append(inp.correction)
            return malformed_result(
                {"agent": "implementation_reviewer"}, agent=AgentRole.IMPLEMENTATION_REVIEWER, summary="I read the change."
            )

    implementation_reviewer = VerdictlessReviewer(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=False),
            checkpointer,
            implementation_reviewer=implementation_reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "protocol_breach"
        assert pending[0].payload.get("prompt") is True
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("protocol_breach") is not None
        assert (snapshot.values or {}).get("attempts", 0) == 0

        # Continue with a note: only the flag clears, the note reaches the
        # implementation reviewer's next round — and rides along inside the correction
        # round that follows, never replacing the human's guidance — and
        # the implementation reviewer breaches again, right back to the human, still with
        # nothing counted.
        note = "Approve only if the diff matches the task; otherwise reject."
        await store.answer_interrupt(run.id, pending[0].id, "Continue", prompt=note)
        rounds_before = len(implementation_reviewer.sent_answers)
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["escalation"]
        assert pending[0].payload["origin"] == "protocol_breach"
        resumed_answers = implementation_reviewer.sent_answers[rounds_before:]
        assert len(resumed_answers) == 2
        assert note in (resumed_answers[0] or "")
        assert note in (resumed_answers[1] or "")
        resumed_corrections = implementation_reviewer.sent_corrections[rounds_before:]
        # The note keeps riding the answer while the breach text rides the
        # correction section of the same inbox — the human's guidance is
        # never replaced by the factory's.
        assert len(resumed_corrections) == 2
        assert "no usable verdict" in (resumed_corrections[1] or "")
        assert resumed_corrections[0] is None
        assert all(note not in (answer or "") for answer in implementation_reviewer.sent_answers[:rounds_before])
        snapshot = await runner.graph.aget_state(
            {"configurable": {"thread_id": run.id}}
        )
        assert (snapshot.values or {}).get("attempts", 0) == 0
        order = _phase_order(await store.list_events(run.id))
        assert order[-1] == "escalation"
        assert order[-2] == "implementation_reviewer"

        await store.answer_interrupt(run.id, pending[0].id, "Cancel")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)
        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED


async def test_an_implementation_reviewer_question_returns_to_its_asker(settings: Settings) -> None:
    """The implementation reviewer asks through the shared clarify; asking is not rejecting.

    The question pauses the run tagged with its routing — the implementation reviewer
    asked, the answer returns to `implementation_reviewer` — and the resumed round
    delivers the answer to the implementation reviewer's own session alone. No feedback
    section exists, the failure count stands still, and the second round
    judges with the answer in context before approving.
    """
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings, ask=True)
    answer = (
        "No — the fixture's own tests are the connector's contract; judge "
        "the run's diff alone."
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, implementation_reviewer=implementation_reviewer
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
        assert pending[0].payload["agent"] == "implementation_reviewer"
        assert pending[0].payload["return_to"] == "implementation_reviewer"

        # Asking counted as nothing: no verdict, no feedback, no failed
        # round — the keys the rejection would have written were never
        # written at all.
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["question_agent"] == "implementation_reviewer"
        assert values.get("attempts", 0) == 0
        assert values.get("review_feedback") is None
        assert values.get("delegate") is None

        await store.answer_interrupt(run.id, pending[0].id, answer)

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The answer returned to the implementation reviewer's own session: the same fake
        # session judged twice, the second round with the answer in it,
        # and the routing is spent once the verdict lands.
        assert implementation_reviewer.sent_runs == [run.id, run.id]
        assert implementation_reviewer.sent_answers == [None, answer]
        assert agent.closed_runs == [run.id]

        order = _phase_order(await store.list_events(run.id))
        assert order.count("implementation_reviewer") == 2
        assert order[-1] == "done"
        values = (
            await runner.graph.aget_state({"configurable": {"thread_id": run.id}})
        ).values
        assert values["review_approved"] is True
        assert values.get("attempts", 0) == 0


async def test_the_implementation_reviewer_sees_what_the_human_answered_every_agent(
    settings: Settings,
) -> None:
    """Every answer reaches the implementation reviewer: each agent's, and escalation notes."""
    settings = settings.model_copy(update={"attempts": 1})
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    implementation_reviewer = FakeImplementationReviewerAgent(
        settings,
        script=[
            {"question": "Is the version pin enough?"},
            {"approved": False, "feedback": {"tester": "none", "implementer": "Pin it."}},
        ],
    )

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings, ask=True),
            checkpointer,
            orchestrator=FakeOrchestratorAgent(settings, ask=True),
            tester=FakeTesterAgent(settings, ask=True),
            implementation_reviewer=implementation_reviewer,
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        expected = []
        while claimed := await store.claim_next():
            await runner.execute(claimed)
            for item in await store.list_interrupts(run.id, InterruptStatus.PENDING):
                if item.kind.value == "escalation":
                    asker, answer = "factory", "I accept the version pin."
                    await store.answer_interrupt(run.id, item.id, "Continue", prompt=answer)
                else:
                    asker = AgentRole(item.payload["agent"]).label
                    answer = f"The answer for the {asker}."
                    await store.answer_interrupt(run.id, item.id, answer)
                expected.append((asker, item.body, answer))

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

    seen = [
        [(item.asker, item.question, item.answer) for item in answers]
        for answers in implementation_reviewer.sent_human_answers
    ]
    assert {asker for asker, _, _ in expected} == {
        "orchestrator", "tester", "implementer", "implementation reviewer", "factory",
    }
    assert {asker for asker, _, _ in seen[0]} == {"orchestrator", "tester", "implementer"}
    # Oldest first, and complete by the last review.
    assert seen[-1] == expected
