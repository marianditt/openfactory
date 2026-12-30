import asyncio
import re
import subprocess
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from support import GATE_CHECKS, new_store, status_of

from openfactory.agents.base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResultDone,
    AgentRole,
)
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
from openfactory.gate_reports import list_rounds, load_round, read_output
from openfactory.languages import project_checks
from openfactory.models import (
    CheckSpec,
    CommitDecision,
    DelegateDecision,
    InterruptKind,
    InterruptStatus,
    RunCreate,
    RunStatus,
    TestCounts,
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

_TASK = "Add a health check endpoint"


register_repo_provider("fixture", FixtureRepoProvider)


@pytest.fixture
def settings(demo_settings, gate_checks) -> Settings:  # noqa: ARG001 - patches what the gates find
    return demo_settings(repo_connector="fixture")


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

    async def run(self, workspace: Path, checks, **options):
        stage = checks[0].stage if checks else "precommit"
        self.order.append(f"gate:{stage}")
        saved, self.fail_times = self.fail_times, self.fail_stages.get(
            stage, self.fail_times
        )
        try:
            return await super().run(workspace, checks, **options)
        finally:
            self.fail_times = saved


def _scripted(settings: Settings) -> ScriptedRebaseProvider:
    """One scripted provider instance wired in as the run's repo connector."""
    provider = ScriptedRebaseProvider(settings)
    register_repo_provider("scripted", lambda _settings: provider)
    settings.repo_connector = "scripted"
    return provider


@asynccontextmanager
async def _graph(settings: Settings, store: Store, agent, **roles):
    """A runner over the settings' checkpoint database."""
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        recorder = EventRecorder(store, EventBus())
        yield GraphRunner(settings, store, recorder, agent, checkpointer, **roles)


async def _execute_next(store: Store, runner: GraphRunner):
    """Claim the queued run and execute it; return the claim."""
    claimed = await store.claim_next()
    assert claimed is not None
    await runner.execute(claimed)
    return claimed


async def _start(store: Store, runner: GraphRunner, task: str = _TASK):
    run = await store.create_run(RunCreate(task=task))
    await _execute_next(store, runner)
    return run


@asynccontextmanager
async def _started(settings: Settings, agent, task: str = _TASK, **roles):
    """A new store and runner with one run already executed once."""
    store = await new_store(settings)
    async with _graph(settings, store, agent, **roles) as runner:
        yield store, runner, await _start(store, runner, task)


@asynccontextmanager
async def _paused(settings: Settings, agent, task: str = _TASK, **roles):
    """`_started`, with the run waiting for the human."""
    async with _started(settings, agent, task, **roles) as (store, runner, run):
        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        yield store, runner, run


def _relay_roles(settings: Settings):
    """The default orchestrator, tester, and implementer, none of them asking."""
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    return orchestrator, tester, FakeAgent(settings, ask=False)


@asynccontextmanager
async def _rejected_once(settings: Settings, feedback: dict):
    """A run through a reviewer that rejects with `feedback`, then approves."""
    orchestrator, tester, agent = _relay_roles(settings)
    reviewer = FakeImplementationReviewerAgent(
        settings, script=[{"approved": False, "feedback": feedback}]
    )
    async with _started(
        settings,
        agent,
        orchestrator=orchestrator,
        tester=tester,
        implementation_reviewer=reviewer,
    ) as (store, runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        yield store, runner, run, (orchestrator, tester, agent)


@asynccontextmanager
async def _unfixable(settings: Settings):
    """A run paused on a lint gate that never passes, after one failed round."""
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=99)
    async with _paused(
        settings, agent, "Add something unfixable", gate=gate
    ) as (store, runner, run):
        yield store, runner, run, agent


async def _execute_until_sending(store: Store, runner: GraphRunner, agent, task: str):
    """Start executing a new run; return it once the agent is mid-send."""
    run = await store.create_run(RunCreate(task=task))
    claimed = await store.claim_next()
    assert claimed is not None
    executing = asyncio.create_task(runner.execute(claimed))
    await asyncio.wait_for(agent.in_send.wait(), timeout=15)
    return run, executing


async def _single_commit_run(settings: Settings, agent, task: str, **roles):
    """A succeeded run whose work is exactly one commit on its base."""
    async with _started(settings, agent, task, **roles) as (store, _runner, run):
        pass
    finished = await status_of(store, run.id, RunStatus.SUCCEEDED)
    workspace = settings.workspaces_dir / run.id
    assert _git("rev-list", "--count", f"{finished.base_sha}..HEAD", cwd=workspace) == "1"
    return store, run.id, workspace


class _QuestioningOrchestrator(FakeOrchestratorAgent):
    """Asks `question` once, on the first request that `wants` accepts."""

    def __init__(self, settings: Settings, wants, question: str) -> None:
        super().__init__(settings)
        self.wants = wants
        self.question = question
        self.asked = False

    async def send(self, **kwargs):
        if not self.asked and self.wants(kwargs["request"]):
            self.asked = True
            return AgentQuestion(agent=AgentRole.ORCHESTRATOR, question=self.question)
        return await super().send(**kwargs)


async def _pending(store: Store, run_id: str) -> list:
    return await store.list_interrupts(run_id, InterruptStatus.PENDING)


async def _escalation(store: Store, run_id: str, origin: str | None = None):
    """The one pending escalation, optionally of a given origin."""
    pending = await _pending(store, run_id)
    assert [item.kind.value for item in pending] == ["escalation"]
    if origin is not None:
        assert pending[0].payload["origin"] == origin
    return pending[0]


async def _clarify(store: Store, run_id: str, asker: str):
    """The one pending question, routed from and back to `asker`."""
    pending = await _pending(store, run_id)
    assert len(pending) == 1
    assert pending[0].kind.value == "clarify"
    assert pending[0].payload["agent"] == asker
    assert pending[0].payload["return_to"] == asker
    return pending[0]


async def _cancel(store: Store, runner: GraphRunner, run_id: str):
    """Answer the pending decision with Cancel and check the run ended so."""
    await _answer(store, runner, run_id, "Cancel")
    return await status_of(store, run_id, RunStatus.CANCELLED)


async def _resume_verification(store: Store, runner: GraphRunner, run_id: str) -> None:
    await store.requeue_for_verification(run_id)
    assert (await _execute_next(store, runner)).resume_verify is True


async def _state(runner: GraphRunner, run_id: str) -> dict:
    snapshot = await runner.graph.aget_state({"configurable": {"thread_id": run_id}})
    return snapshot.values or {}


async def _drive(settings: Settings, store: Store, agent, gate, **roles) -> str:
    """Run one task through the graph to a terminal state; return the run id."""
    async with _graph(settings, store, agent, gate=gate, **roles) as runner:
        return (await _start(store, runner, "Add a scripted helper")).id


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


def _assert_falsifying_test_beside_fixture(workspace: Path) -> None:
    assert (workspace / "tests" / "test_greeting.py").read_text(
        encoding="utf-8"
    ) == (
        "from demo.greeting import greet\n"
        "\n"
        "\n"
        "def test_greet() -> None:\n"
        '    assert greet("factory") == "Hello, factory!"\n'
    )


async def _assert_relay_events(store: Store, run_id: str) -> None:
    events = await store.list_events(run_id)
    types = [event.type for event in events]
    assert "phase.started" in types
    assert "interrupt.created" in types
    assert "artifact.updated" in types
    phases = {event.data.get("phase") for event in events if event.type == "phase.started"}
    assert {
        "prepare", "orchestrator", "tester", "clarify", "implementer", "commit", "rebase",
        "checks", "tests", "done",
    } <= phases


async def test_fake_run_pauses_then_completes(settings: Settings) -> None:
    agent = FakeAgent(settings)

    async with _paused(settings, agent) as (store, runner, run):
        # The implementer asked the orchestrator, which passed it on.
        pending = await _clarify(store, run.id, "orchestrator")
        assert pending.body

        # The checkpoint carries the routing across the pause: who gets the
        # human's answer, and which delegate still waits for its own.
        values = await _state(runner, run.id)
        assert values["question"] == "Should I add a unit test for the new module?"
        assert values["question_agent"] == "orchestrator"
        assert values["open_question"].role == "implementer"

        await store.answer_interrupt(run.id, pending.id, "Yes, add a test")
        assert (await _execute_next(store, runner)).resume is True

        finished = await status_of(store, run.id, RunStatus.SUCCEEDED)
        assert finished.commit_sha
        assert finished.summary

        # The answer reached the asker's own session in its next brief, and
        # the routing is spent once the round completes.
        assert agent.sent_runs == [run.id, run.id]
        assert agent.sent_answers == [None, None]
        assert "Yes, add a test" in agent.sent_briefs[-1]
        assert agent.closed_runs == [run.id]
        values = await _state(runner, run.id)
        assert values["question_agent"] is None
        assert values["open_question"] is None

        workspace = settings.workspaces_dir / run.id
        diff, files = await FixtureRepoProvider(settings).diff(workspace)
        assert "factory_report.py" in diff
        # The tester's falsifying test rides the same single commit as the
        # implementer's source: it was written before any implementation
        # existed, and the fixture's own test sits untouched beside it.
        assert "tests/test_factory_report.py" in files
        _assert_falsifying_test_beside_fixture(workspace)
        assert "OpenFactory" in (
            workspace / "tests" / "test_factory_report.py"
        ).read_text(encoding="utf-8")

        await _assert_relay_events(store, run.id)


@pytest.mark.parametrize(
    "expected",
    ["Routing round", "Writing tests", "Running checks (1)", "Running tests (1)"],
)
async def test_phases_are_announced_in_consistent_wording(
    settings: Settings, expected: str
) -> None:
    GATE_CHECKS[:] = [
        CheckSpec(name="static", command="make lint"),
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
    ]
    store = await new_store(settings)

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
    orchestrator, tester, agent = _relay_roles(settings)

    async with _started(
        settings, agent, orchestrator=orchestrator, tester=tester
    ) as (store, runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

        _assert_briefs_reached_the_delegates(orchestrator, tester, agent)

        # The run walked the relay in order: prepare, orchestrator, tester,
        # orchestrator, implementer, orchestrator, commit.
        order = _phase_order(await store.list_events(run.id))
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
        await _assert_commit_checkpoint(runner, run.id)


def _assert_briefs_reached_the_delegates(orchestrator, tester, agent) -> None:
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
    _assert_structured_commit(orchestrator.decisions[2])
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


def _assert_structured_commit(commit_decision: dict) -> None:
    """A commit decision: message, version, merge request texts, no brief."""
    assert commit_decision["brief"] is None
    assert commit_decision["commit"]["message"]
    assert commit_decision["commit"]["version"] in ("patch", "minor", "major")
    assert commit_decision["commit"]["mr_title"]
    assert commit_decision["commit"]["mr_description"]


async def _assert_commit_checkpoint(runner: GraphRunner, run_id: str) -> None:
    values = await _state(runner, run_id)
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]  # the gates really run
    orchestrator = FakeOrchestratorAgent(settings)
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings)

    async with _started(
        settings, agent, orchestrator=orchestrator, gate=gate
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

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

        _assert_implementer_stayed_blind(agent)

        # The gates ran and passed, with both authors' tests intact: the
        # fixture's file untouched, the run's tester's file beside it.
        assert gate.calls.get("precommit") == 1
        workspace = settings.workspaces_dir / run.id
        _assert_falsifying_test_beside_fixture(workspace)
        assert sorted(path.name for path in (workspace / "tests").iterdir()) == [
            "test_factory_report.py",
            "test_greeting.py",
        ]


def _assert_implementer_stayed_blind(agent: FakeAgent) -> None:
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
    orchestrator, tester, agent = _relay_roles(settings)

    async with _started(
        settings, agent, orchestrator=orchestrator, tester=tester
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

        # The relay in order: the orchestrator delegates to the tester, the
        # tests are written from its brief, the orchestrator delegates to
        # the implementer, and only then does the implementer code.
        order = _phase_order(await store.list_events(run.id))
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
    agent = FakeAgent(settings, ask=False)
    tester = FakeTesterAgent(settings)

    async with _started(settings, agent, tester=tester) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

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
    agent = FakeAgent(settings, ask=False)

    _store, _run_id, workspace = await _single_commit_run(settings, agent, "One commit for both")

    _, files = await FixtureRepoProvider(settings).diff(workspace)
    assert "tests/test_factory_report.py" in files
    assert "src/demo/factory_report.py" in files


class _KnowingOrchestrator(FakeOrchestratorAgent):
    """Finds every answer in the repository, once its `first` decisions are spent."""

    def __init__(self, settings: Settings, *first: dict) -> None:
        super().__init__(settings)
        self.first = list(first)

    async def send(self, *, request, emit):
        asked = request.open_question
        if asked is None:
            return await super().send(request=request, emit=emit)
        self._record(request)
        answer = {"role": asked.role, "brief": "Answer to your question: yes"}
        decision = DelegateDecision.model_validate(self.first.pop(0) if self.first else answer)
        return self._delegated(decision, "Answered the question")


class _AlwaysAskingTester(FakeTesterAgent):
    async def send(self, *, request, emit):  # noqa: ARG002
        self._record(request)
        return AgentQuestion(agent=self.agent, question="Which module?")


_EARLY_COMMIT = {
    "role": "commit",
    "commit": {"message": "m", "version": "patch", "mr_title": "t", "mr_description": "d"},
}


def _asking(settings: Settings, role: AgentRole):
    """Both delegates, of which the given one asks before it works."""
    tester = FakeTesterAgent(settings, ask=role == AgentRole.TESTER)
    agent = FakeAgent(settings, ask=role == AgentRole.IMPLEMENTER)
    return tester, agent, tester if role == AgentRole.TESTER else agent


@pytest.mark.parametrize("role", [AgentRole.TESTER, AgentRole.IMPLEMENTER])
async def test_a_delegate_asks_the_orchestrator_not_the_human(
    settings: Settings, role: AgentRole
) -> None:
    """The question reaches the orchestrator whole, and its brief answers it."""
    tester, agent, asker = _asking(settings, role)
    orchestrator = _KnowingOrchestrator(settings)

    async with _started(
        settings, agent, tester=tester, orchestrator=orchestrator
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

        assert await store.list_interrupts(run.id) == []
        (asked,) = [item for item in orchestrator.sent_questions if item]
        assert asked.role == role
        events = await store.list_events(run.id)
        assert asked.question in [event.data.get("question") for event in events]
        assert asker.sent_runs == [run.id, run.id]
        assert asker.sent_briefs[-1] == "Answer to your question: yes"


async def test_an_open_question_blocks_the_commit(settings: Settings) -> None:
    """An early commit is corrected once in the same session; then the answer goes out."""
    tester, agent, _ = _asking(settings, AgentRole.TESTER)
    orchestrator = _KnowingOrchestrator(settings, _EARLY_COMMIT)

    async with _started(
        settings, agent, tester=tester, orchestrator=orchestrator
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

    (correction,) = [text for text in orchestrator.sent_corrections if text]
    assert "the tester's question is still open" in correction
    assert len(tester.sent_runs) == 2


async def test_insisting_on_a_commit_past_a_question_asks_the_human(settings: Settings) -> None:
    tester, agent, _ = _asking(settings, AgentRole.TESTER)
    orchestrator = _KnowingOrchestrator(settings, _EARLY_COMMIT, _EARLY_COMMIT)

    async with _paused(
        settings, agent, tester=tester, orchestrator=orchestrator
    ) as (store, runner, run):
        await _escalation(store, run.id, "protocol_breach")
        assert (await _state(runner, run.id)).get("commit_sha") is None

        # The question survives the escalation, and Continue gets it answered.
        await _answer(store, runner, run.id, "Continue")
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        assert len(tester.sent_runs) == 2


async def test_questions_count_as_rounds_of_the_delegate(settings: Settings) -> None:
    """A delegate that only asks cannot keep the orchestrator busy forever."""
    settings.attempts = 2
    tester = _AlwaysAskingTester(settings)

    async with _paused(
        settings,
        FakeAgent(settings, ask=False),
        tester=tester,
        orchestrator=_KnowingOrchestrator(settings),
    ) as (store, runner, run):
        await _escalation(store, run.id, "delegates")
        assert len(tester.sent_runs) == settings.attempts + 1
        assert (await _state(runner, run.id))["open_question"].question == "Which module?"


async def test_a_question_during_a_conflict_keeps_the_conflict(settings: Settings) -> None:
    """The rebase goes on only when the question is answered, even if the other
    delegate worked in between."""

    class AsksAboutConflict(FakeTesterAgent):
        async def send(self, *, request, emit):
            conflicted = "<<<<<<<" in (
                request.workspace / "tests" / "test_greeting.py"
            ).read_text(encoding="utf-8")
            if conflicted and "Answer" not in (request.brief or ""):
                self._record(request)
                return AgentQuestion(agent=self.agent, question="Which side wins?")
            return await super().send(request=request, emit=emit)

    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    provider = _scripted(settings)
    provider.rebases = [_mixed_conflict]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]
    tester = AsksAboutConflict(settings)
    orchestrator = _KnowingOrchestrator(
        settings, {"role": "implementer", "brief": "Resolve the source side."}
    )

    async with _started(
        settings,
        FakeAgent(settings, ask=False),
        tester=tester,
        orchestrator=orchestrator,
        gate=RecordingGate(settings, provider.order),
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

    # Asked, relayed to the implementer first, still open, then answered.
    questions = zip(orchestrator.sent_questions, orchestrator.sent_conflicts, strict=True)
    during = [conflict for asked, conflict in questions if asked]
    assert len(during) == 2 and all(during)
    assert provider.order == ["rebase", "continue", "gate:precommit"]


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
    rogue = FakeTesterAgent(settings, rogue_files=["src/demo/rogue.py"])
    agent = FakeAgent(settings, ask=False)

    async with _paused(settings, agent, tester=rogue) as (store, runner, run):
        pending = await _escalation(store, run.id, "view_violation")
        assert "src/demo/rogue.py" in (pending.body or "")
        assert "tests/**" in (pending.body or "")

        await _assert_uncounted_violation(runner, run.id, "tester", "src/demo/rogue.py")

        # The violation belongs to the testing phase: no code round ran.
        phases = await _phases(store, run.id)
        assert phases == {"prepare", "orchestrator", "tester", "escalation"}
        assert agent.sent_runs == []

        # Cancel ends the run as cancelled, not failed.
        await _cancel(store, runner, run.id)
        assert await _pending(store, run.id) == []


async def _assert_uncounted_violation(
    runner: GraphRunner, run_id: str, role: str, offender: str
) -> None:
    """Nothing was counted, and the checkpoint names who wrote what."""
    values = await _state(runner, run_id)
    assert values.get("attempts", 0) == 0
    assert values.get(f"{role}_rounds", 0) == 0
    violation = values.get("view_violation")
    assert violation is not None
    assert violation.role == role
    assert violation.offenders == [offender]


async def test_an_implementer_change_at_a_test_path_escalates(
    settings: Settings,
) -> None:
    """The implementer's side of the barrier, enforced on real changes.

    The implementer's changed files are derived from the workspace — never
    reported — and a derived change at a declared test path is never
    accepted: the first violation escalates to the human at once, with
    nothing counted, even when the tool denies were bypassed.
    """
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False, rogue_files=["tests/test_greeting.py"])

    async with _paused(
        settings, agent, orchestrator=orchestrator, tester=tester
    ) as (store, runner, run):
        pending = await _escalation(store, run.id, "view_violation")
        assert "tests/test_greeting.py" in (pending.body or "")
        assert "tests/**" in (pending.body or "")

        await _assert_uncounted_violation(
            runner, run.id, "implementer", "tests/test_greeting.py"
        )

        events = await store.list_events(run.id)
        phases = set(_phase_order(events))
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
    class RogueBeforeQuestion(FakeTesterAgent):
        async def send(self, *, request, emit):
            inp = request.for_role(self.agent)
            if not inp.brief.startswith("Answer"):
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

    async with _paused(settings, agent, tester=rogue) as (store, _runner, run):
        pending = await _escalation(store, run.id, "view_violation")
        assert "src/demo/rogue.py" in (pending.body or "")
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

    async with _started(
        settings, agent, orchestrator=orchestrator
    ) as (store, runner, run):
        await _assert_flagged_uncounted(store, runner, run.id)

        # Continue re-enters the orchestrator; the still-roguish implementer
        # violates again, so the human is asked again with nothing counted.
        await _answer(store, runner, run.id, "Continue")
        await _assert_flagged_uncounted(store, runner, run.id)

        await _cancel(store, runner, run.id)
        assert await _pending(store, run.id) == []


async def _assert_flagged_uncounted(
    store: Store, runner: GraphRunner, run_id: str
) -> None:
    await _escalation(store, run_id, "view_violation")
    values = await _state(runner, run_id)
    assert values.get("attempts", 0) == 0
    assert values.get("implementer_rounds", 0) == 0
    assert values.get("view_violation") is not None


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
    orchestrator = FakeOrchestratorAgent(settings, ask=True)
    tester = FakeTesterAgent(settings)
    agent = FakeAgent(settings, ask=False)
    answer = "Cover it; the fixture's demo module is the target"

    async with _paused(
        settings, agent, orchestrator=orchestrator, tester=tester
    ) as (store, runner, run):
        pending = await _clarify(store, run.id, "orchestrator")

        # The checkpoint carries the routing across the pause: the
        # orchestrator asked, and no decision exists yet.
        values = await _state(runner, run.id)
        assert values["question_agent"] == "orchestrator"
        assert values["delegate"] is None
        assert values["brief"] is None

        await store.answer_interrupt(run.id, pending.id, answer)
        assert (await _execute_next(store, runner)).resume is True

        await status_of(store, run.id, RunStatus.SUCCEEDED)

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
        values = await _state(runner, run.id)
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
    store = await new_store(settings)

    for decision in ({"role": "planner", "brief": "Do something"}, {"role": "implementer"}, {"role": "tester", "brief": "  "}):
        orchestrator = FakeOrchestratorAgent(settings, delegate=decision)
        agent = FakeAgent(settings, ask=False)
        async with _graph(settings, store, agent, orchestrator=orchestrator) as runner:
            run = await _start(store, runner)
            await status_of(store, run.id, RunStatus.NEEDS_INPUT)
            pending = await _escalation(store, run.id, "protocol_breach")
            assert "no usable delegate decision" in (pending.body or "")
            _assert_corrected_once(orchestrator, "no usable delegate decision")
            phases = await _phases(store, run.id)
            assert phases == {"prepare", "orchestrator", "escalation"}
            values = await _state(runner, run.id)
            assert values.get("attempts", 0) == 0
            assert values.get("protocol_breach") is not None


def _assert_corrected_once(role, breach: str) -> None:
    """Two sends, two corrections, the breach text riding the second.

    The correction has its own inbox section, never the human's answer channel.
    """
    assert len(role.sent_answers) == 2
    assert len(role.sent_corrections) == 2
    assert breach in (role.sent_corrections[1] or "")
    assert role.sent_corrections[0] is None


async def _phases(store: Store, run_id: str) -> set:
    return set(_phase_order(await store.list_events(run_id)))


async def test_an_implementer_brief_naming_a_test_path_is_relayed(
    settings: Settings,
) -> None:
    """Path mentions in a brief are pointers, not content leaks.

    The orchestrator sees the full repository and may name declared test
    paths in an implementer brief (or source paths in a tester brief). Only
    file *content* is gated by the role views, so mentioning a test path does
    not fail the run or park it on the human.
    """
    brief = "Update tests/test_greeting.py to cover the new behavior."

    class OnceThenCommit(FakeOrchestratorAgent):
        calls = 0

        async def send(self, *, request, emit):
            self.calls += 1
            if self.calls == 1:
                return await super().send(request=request, emit=emit)
            await self._log(emit, "The work is done; committing it.")
            return _commit_reply()

    orchestrator = OnceThenCommit(
        settings, delegate={"role": "implementer", "brief": brief}
    )
    agent = FakeAgent(settings, ask=False)

    async with _started(
        settings, agent, orchestrator=orchestrator
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        assert agent.sent_briefs == [brief]
        assert await _pending(store, run.id) == []


def _commit_reply() -> AgentDone:
    """An orchestrator round that chooses to commit."""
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 3  # the conflict itself stays below the gate bound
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
                return _commit_reply()
            return await super().send(**kwargs)

    orchestrator = CommittingThroughConflict(settings)
    gate = RecordingGate(settings, provider.order)

    async with _paused(
        settings, agent, "Add a scripted helper", orchestrator=orchestrator, gate=gate
    ) as (store, runner, run):
        run_id = run.id

        # The first violation is the human's to judge — immediately, uncounted.
        pending = await _escalation(store, run_id, "conflict_ignored")
        assert "unresolved conflicts" in (pending.body or "")
        # The violation counted nothing: the stopped rebase's single attempt
        # is all that exists.
        values = await _state(runner, run_id)
        assert values.get("attempts", 0) == 1
        assert values.get("conflict_ignored") is True
        # The conflict was never continued, and no gate ever judged the
        # half-moved workspace.
        assert provider.order == ["rebase"]

        # Continue is surgical: only the violation flag clears — the
        # conflict stays, the counters keep their counts — and the
        # orchestrator, still pressed by the same fake, violates again at
        # once. Every violation is a first violation.
        await _answer(store, runner, run_id, "Continue")
        await _escalation(store, run_id, "conflict_ignored")
        assert (await _state(runner, run_id)).get("attempts", 0) == 1
        assert provider.order == ["rebase"]

        # The run can leave the loop the way it always could.
        await _cancel(store, runner, run_id)
        assert await _pending(store, run_id) == []


async def test_prepare_enforces_the_layout_contract(settings: Settings) -> None:
    """The root `apps:` registry gates the run at `prepare`.

    A workspace whose manifest declares an app that does not exist fails
    there — the error naming the app, its path, and its test globs, before
    any agent sees the tree — while the stock fixture, which declares its
    own layout and conforms, proceeds past the gate into the agent phase.
    """
    store = await new_store(settings)

    # The broken workspace: its manifest names an app that is not there.
    settings.repo_connector = "ghost-layout"
    async with _graph(settings, store, FakeAgent(settings)) as broken_runner:
        broken = await _start(store, broken_runner)

        failed = await status_of(store, broken.id, RunStatus.FAILED)
        assert "'ghost'" in (failed.error or "")
        assert "src/ghost" in (failed.error or "")
        assert "'tests/**'" in (failed.error or "")
        assert await _phases(store, broken.id) == {"prepare"}
        assert await _pending(store, broken.id) == []

    # The stock fixture declares its layout and conforms: the same task,
    # through the same gate, proceeds to the agent's question.
    settings.repo_connector = "fixture"
    async with _graph(settings, store, FakeAgent(settings)) as conforming_runner:
        conforming = await store.create_run(RunCreate(task=_TASK))
        assert (await _execute_next(store, conforming_runner)).id == conforming.id

        await status_of(store, conforming.id, RunStatus.NEEDS_INPUT)
        events = await store.list_events(conforming.id)
        phases = set(_phase_order(events))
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2  # authorize one relay round before escalating
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    gate = FakeGate(settings, fail_times=1)

    async with _started(
        settings,
        agent,
        "Add a lint-clean helper",
        orchestrator=orchestrator,
        tester=tester,
        gate=gate,
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

        # The raw failing report went only to the orchestrator's session and
        # the human-facing event stream; the implementer got the
        # orchestrator's brief instead, never the report.
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 1
        assert reports[0] == {"static": "fake failure #1\n"}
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
        published = _failed_checks(events)
        assert published
        workspace = settings.workspaces_dir / run.id
        gate_round = load_round(workspace, published[0].data["report"])
        assert read_output(workspace, gate_round, gate_round.steps[0]) == "fake failure #1\n"
        # The failed gate looped back through orchestrator → implementer →
        # orchestrator → commit, reattaching each role's own session; the
        # tester's initial round was spent.
        assert orchestrator.sent_runs == [run.id] * 5
        assert tester.sent_runs == [run.id]
        assert agent.sent_runs == [run.id, run.id]
        assert agent.closed_runs == [run.id]
        order = _phase_order(events)
        assert order[:9] == [
            "prepare", "orchestrator", "tester", "orchestrator", "implementer",
            "orchestrator", "commit", "rebase", "checks",
        ]
        assert order[9:14] == ["orchestrator", "implementer", "orchestrator", "commit", "rebase"]

        assert len(_gate_events(events, "checks")) == 2
        assert published[0].data["failed"] == ["static"]


def _failed_checks(events) -> list:
    return [
        event
        for event in events
        if event.type == "phase.finished"
        and event.data.get("phase") == "checks"
        and event.data.get("passed") is False
    ]


async def test_fix_rounds_amend_the_single_run_commit(settings: Settings) -> None:
    """A fix round amends the run commit instead of stacking another one."""
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)

    store, run_id, _workspace = await _single_commit_run(
        settings, agent, "Amend, don't stack", gate=gate
    )

    commits = [
        event
        for event in await store.list_events(run_id)
        if event.type == "phase.finished" and event.data.get("phase") == "commit"
    ]
    assert [event.data["amend"] for event in commits] == [False, True]


async def test_checks_test_stage_relays_before_publish(settings: Settings) -> None:
    GATE_CHECKS[:] = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.attempts = 2  # authorize one relay round before escalating
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=1)

    async with _started(
        settings, agent, "Add a tested helper", orchestrator=orchestrator, gate=gate
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)

        # One failed test round, one orchestrator-led delegation, then a
        # passing test. The raw report reached only the orchestrator; the
        # implementer received its brief instead.
        assert len(_gate_events(await store.list_events(run.id), "tests")) == 2
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 1
        assert reports[0] == {"tests": "fake failure #1\n"}
        assert agent.sent_reports == [None, None]
        assert orchestrator.decisions[-2]["role"] == "implementer"
        assert orchestrator.decisions[-1]["role"] == "commit"
        assert agent.sent_briefs[-1] == orchestrator.decisions[-2]["brief"]


async def test_checks_exhaustion_escalates_then_cancel_cancels(settings: Settings) -> None:
    # One failed gate round (threshold 1) pauses for a decision.
    async with _unfixable(settings) as (store, runner, run, agent):
        pending = await _escalation(store, run.id)
        assert pending.payload["choices"] == ["Continue", "Cancel"]
        # The destructive choice is marked in the payload; the cockpit styles
        # exactly these as danger buttons instead of guessing from the label.
        assert pending.payload["destructive"] == ["Cancel"]
        assert "- static: failed" in (pending.body or "")
        assert "checks" in (pending.body or "")

        # Continue gives the same agent another authorized round.
        await _answer(store, runner, run.id, "Continue")

        # Still failing after the fresh round: ask again, then cancel.
        await _escalation(store, run.id)
        cancelled_run = await _cancel(store, runner, run.id)
        assert cancelled_run.error == "cancelled by user"
        # The cancel path closes the session and leaves no pending decision.
        assert agent.closed_runs == [run.id]
        assert await _pending(store, run.id) == []


async def test_five_unresolved_gate_failures_reach_the_default_bound(
    settings: Settings,
) -> None:
    """The unset bound is 5: four failures authorize relays, the fifth asks.

    The default is what production runs with, so it is pinned here: a
    failing gate round below the bound must not escalate — only the fifth
    unresolved failure pauses the run for a Continue/Cancel decision.
    """
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    # attempts stays unset — the default is the value under test.
    assert settings.attempts == 5
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=99)

    # The fifth unresolved failure is what pauses the run for a decision.
    async with _paused(
        settings, agent, "Outlast the relay rounds", orchestrator=orchestrator, gate=gate
    ) as (store, _runner, run):
        pending = await _escalation(store, run.id)
        assert "5 attempt(s)" in (pending.body or "")
        # The gate ran five failing rounds; only the first four reports went
        # back to the orchestrator as authorized delegation rounds.
        assert gate.calls["precommit"] == 5
        # Both raw reports reached the orchestrator alone — with their
        # per-round numbering; the implementer got only relayed briefs.
        assert agent.sent_reports == [None, None, None, None, None]
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 4
        for report in reports:
            assert "fake failure" in report["static"]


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
    agent = FakeAgent(settings, ask=False)
    # Always the implementer, never the tester, never commit.
    orchestrator = FakeOrchestratorAgent(settings, role="implementer")

    # The third implementer call — past the bound of two — is what asks.
    async with _paused(
        settings, agent, "Loop the relay forever", orchestrator=orchestrator
    ) as (store, runner, run):
        pending = await _escalation(store, run.id, "delegates")
        assert "called the tester 0 time(s)" in (pending.body or "")
        assert "and the implementer 3 time(s)" in (pending.body or "")
        assert "past the 2-round bound" in (pending.body or "")
        # The delegate bound is its own counter: no gate ran and no attempt
        # was spent — the run never reached a commit to gate.
        values = await _state(runner, run.id)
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
        await _answer(store, runner, run.id, "Continue")

        pending = await _escalation(store, run.id, "delegates")
        assert "and the implementer 3 time(s)" in (pending.body or "")

        # The run can leave the loop the way it always could.
        await _cancel(store, runner, run.id)
        assert agent.closed_runs == [run.id]


async def test_continue_resets_the_attempt_count(settings: Settings) -> None:
    """Continue grants a fresh batch of attempts before asking again."""
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=3)

    # Two failures reach the threshold and pause for the human.
    async with _paused(
        settings, agent, "Retry after a decision", gate=gate
    ) as (store, runner, run):
        await _escalation(store, run.id)

        # The third failure is the first of a fresh batch: no second pause.
        assert await _answer(store, runner, run.id, "Continue") is RunStatus.SUCCEEDED
        assert await _pending(store, run.id) == []


async def test_cancelled_escalation_can_resume_verification(settings: Settings) -> None:
    """A run cancelled at escalation can be resumed to rebase+recheck only.

    The human cancelled during escalation; later they resume verification.
    The run must rebase and run checks/tests again, then pass and publish
    without returning to the implementer and without resetting the attempt count.
    """
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)  # fail once -> escalate

    async with _paused(
        settings, agent, "Add cancel then resume", gate=gate
    ) as (store, runner, run):
        pending = await _pending(store, run.id)
        assert len(pending) == 1
        assert pending[0].kind is InterruptKind.ESCALATION

        # User chooses Cancel at escalation.
        await _cancel(store, runner, run.id)
        assert await store.escalation_cancel_eligible(run.id) is True

        # Manual resume verification: no code round, just rebase/checks/tests.
        gate.fail_times = 0
        opens_before = len(agent.sent_runs)
        await _resume_verification(store, runner, run.id)

        await status_of(store, run.id, RunStatus.SUCCEEDED)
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=99)

    async with _started(
        settings, agent, "resume then fail", gate=gate
    ) as (store, runner, run):
        await _cancel(store, runner, run.id)

        opens_before = len(agent.sent_runs)
        await store.requeue_for_verification(run.id)
        await _execute_next(store, runner)

        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        # No code prompt; escalated directly.
        assert len(agent.sent_runs) == opens_before
        pending2 = await _pending(store, run.id)
        assert len(pending2) == 1
        assert pending2[0].kind is InterruptKind.ESCALATION


async def test_escalation_free_text_is_not_an_action(settings: Settings) -> None:
    """Only the defined 'Cancel' choice cancels a run — never prose.

    Free text is reserved for agents, so an unrecognized answer takes the
    non-destructive branch (continue) and the human is asked again.
    """
    async with _unfixable(settings) as (store, runner, run, _agent):
        await _escalation(store, run.id)

        # Prose that used to read as "give up" must keep the run alive.
        status = await _answer(store, runner, run.id, "abort, this is hopeless")
        assert status is RunStatus.NEEDS_INPUT
        await _escalation(store, run.id)

        # The exact choice is the only way to cancel the run.
        await _cancel(store, runner, run.id)


async def test_gate_escalation_continue_re_enters_the_orchestrator(
    settings: Settings,
) -> None:
    """Continue at a gate escalation re-enters the orchestrator, unbriefed.

    No feedback is synthesized and no delegate is statically selected: the
    Continue round hands the same raw gate report back to the orchestrator,
    which relays its own brief. The failed-round count restarts from zero,
    so the next pause needs a full fresh batch of failures.
    """
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=99)

    # Two failures reach the threshold and pause for the human.
    async with _paused(
        settings, agent, "Outlast one decision", orchestrator=orchestrator, gate=gate
    ) as (store, runner, run):
        # The decision names its origin — the failing gate's stage label.
        pending = await _escalation(store, run.id, "checks")
        assert "- static: failed" in (pending.body or "")

        await _answer(store, runner, run.id, "Continue")

        # Every gate failure — including the Continue round — reached the
        # orchestrator raw; no gate report ever reached the implementer.
        reports = [report for report in orchestrator.sent_reports if report]
        assert len(reports) == 3
        assert all("fake failure" in report["static"] for report in reports)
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
        pending = await _escalation(store, run.id, "checks")
        assert "- static: failed" in (pending.body or "")

        # The run can leave the loop the same way it always could.
        await _cancel(store, runner, run.id)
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = FakeGate(settings, fail_times=99)
    note = "Delegate this fix to the tester; the source is already right."

    # Two failures reach the bound; the decision offers the note field.
    async with _paused(
        settings, agent, "Carry a note", orchestrator=orchestrator, gate=gate
    ) as (store, runner, run):
        pending = await _escalation(store, run.id)
        assert pending.payload.get("prompt") is True

        # The human continues, with a note.
        answered = await store.answer_interrupt(
            run.id, pending.id, "Continue", prompt=note
        )
        assert answered is not None
        assert answered.prompt == note
        assert answered.response == "Continue"

        rounds_before = len(orchestrator.sent_answers)
        await _execute_next(store, runner)

        # The run escalated again (the gate keeps failing), and the note
        # reached exactly one orchestrator round — the one right after the
        # Continue — and no delegate ever saw it.
        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        assert orchestrator.sent_answers.count(note) == 1
        assert orchestrator.sent_answers[rounds_before] == note
        assert all(answer is None for answer in agent.sent_answers)
        # The note is spent: the orchestrator round consumed it, and the
        # checkpoint carries no lingering answer.
        assert (await _state(runner, run.id)).get("answer") is None

        # The run can leave the loop the way it always could.
        await _cancel(store, runner, run.id)


def _twice_rejecting_relay(settings: Settings):
    """A two-attempt relay whose reviewer rejects twice, then approves."""
    settings.attempts = 2
    reviewer = FakeImplementationReviewerAgent(
        settings,
        script=[
            {"approved": False},  # below the threshold: the relay re-runs
            {"approved": False},  # at the threshold: the human decides
            {"approved": True},  # the Continue round passes the judgment
        ],
    )
    return FakeAgent(settings, ask=False), FakeOrchestratorAgent(settings), reviewer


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
    agent, orchestrator, implementation_reviewer = _twice_rejecting_relay(settings)

    async with _paused(
        settings,
        agent,
        orchestrator=orchestrator,
        implementation_reviewer=implementation_reviewer,
    ) as (store, runner, run):
        # The origin is the implementation reviewer, and no gate stage rides along — the
        # cockpit maps a stage to a gate, and this decision is not one.
        pending = await _escalation(store, run.id, "implementation_reviewer")
        assert "stage" not in pending.payload
        # The question carries the rejections' own feedback sections.
        assert "rejected the change 2 time(s)" in (pending.body or "")
        assert "Cover the report module's error behavior" in (pending.body or "")

        assert await _answer(store, runner, run.id, "Continue") is RunStatus.SUCCEEDED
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
        _assert_reviewer_decision_events(await store.list_events(run.id))


def _assert_reviewer_decision_events(events) -> None:
    # The decision is its own phase — never the agent review's, never a
    # gate's — and its events name the origin.
    decisions = [
        event for event in events if event.message == "Waiting for a decision"
    ]
    assert decisions
    assert all(
        event.data.get("phase") == "escalation"
        and event.data.get("origin") == "implementation_reviewer"
        for event in decisions
    )
    continued = [event for event in events if event.message == "Continuing"]
    assert continued
    assert all(event.data.get("decision") == "Continue" for event in continued)


async def test_implementation_reviewer_escalation_cancel_cancels_the_run(settings: Settings) -> None:
    """Cancel at an implementation reviewer escalation ends the run like a gate's does.

    The same destructive choice, the same session sweep, the same
    cancelled-at-escalation record — whatever the loop that reached the
    threshold, the run keeps its Resume-verifications option.
    """
    settings.attempts = 1
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])

    async with _paused(
        settings, agent, implementation_reviewer=implementation_reviewer
    ) as (store, runner, run):
        await _escalation(store, run.id, "implementation_reviewer")

        cancelled = await _cancel(store, runner, run.id)
        assert cancelled.error == "cancelled by user"
        assert agent.closed_runs == [run.id]
        assert await _pending(store, run.id) == []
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)  # fail once -> escalate
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])

    async with _started(
        settings,
        agent,
        "Resume past a rejection",
        gate=gate,
        implementation_reviewer=implementation_reviewer,
    ) as (store, runner, run):
        # The gate failed once (threshold 1): pause, then cancel.
        await _escalation(store, run.id, "checks")
        await _cancel(store, runner, run.id)

        # The base may have been fixed since: the gates pass now, but the
        # kept count means the implementation reviewer's rejection is past the threshold
        # — and no agent round runs before the decision.
        gate.fail_times = 0
        opens_before = len(agent.sent_runs)
        await _resume_verification(store, runner, run.id)

        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        assert len(agent.sent_runs) == opens_before
        # The new decision names the loop that failed this time.
        pending = await _escalation(store, run.id, "implementation_reviewer")
        assert "stage" not in pending.payload


async def test_one_rejection_below_the_threshold_never_asks(settings: Settings) -> None:
    """A single rejection below the threshold relays without the human.

    The implementation reviewer's rejection counts as a failed round, but the threshold
    is what bounds the loop: below it the relay re-runs at once and no
    decision interrupt is ever created.
    """
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])

    async with _started(
        settings, agent, implementation_reviewer=implementation_reviewer
    ) as (store, _runner, run):
        pass

    await status_of(store, run.id, RunStatus.SUCCEEDED)
    assert all(
        item.kind is not InterruptKind.ESCALATION
        for item in await store.list_interrupts(run.id)
    )


async def test_failed_run_closes_the_session(settings: Settings) -> None:
    class ExplodingAgent(FakeAgent):
        async def send(self, *args, **kwargs):  # noqa: ARG002
            return AgentFailure(status="error", agent=AgentRole.IMPLEMENTER, error="the model exploded")

    agent = ExplodingAgent(settings)

    async with _started(
        settings, agent, "Do something impossible"
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.FAILED)
        # The runner closes the session when the graph raises.
        assert agent.closed_runs == [run.id]


async def test_cancel_requested_before_execution_stops_before_prepare(
    settings: Settings,
) -> None:
    """A run claimed with a pending cancel never reaches the agent."""
    store = await new_store(settings)
    agent = FakeAgent(settings, ask=False)

    async with _graph(settings, store, agent) as runner:
        run = await store.create_run(RunCreate(task="Never start coding"))
        claimed = await store.claim_next()
        assert claimed is not None

        requested = await store.request_cancel(run.id)
        assert requested is not None
        assert requested.cancel_requested is True

        await runner.execute(claimed)

        cancelled = await status_of(store, run.id, RunStatus.CANCELLED)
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
    store = await new_store(settings)

    class StuckAgent(FakeAgent):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings, ask=False)
            self.in_send = asyncio.Event()

        async def send(self, *args, **kwargs):  # noqa: ARG002
            self.in_send.set()
            await asyncio.sleep(3600)  # the endless loop

    agent = StuckAgent(settings)

    async with _graph(settings, store, agent) as runner:
        run, executing = await _execute_until_sending(store, runner, agent, "Loop forever")
        requested = await store.request_cancel(run.id)
        assert requested is not None
        assert requested.status is RunStatus.RUNNING

        await asyncio.wait_for(executing, timeout=15)

        cancelled = await status_of(store, run.id, RunStatus.CANCELLED)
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
    store = await new_store(settings)

    class SlowQuestionAgent(FakeAgent):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings, ask=True)
            self.in_send = asyncio.Event()

        async def send(self, *args, **kwargs):
            self.in_send.set()
            await asyncio.sleep(0.2)
            return await super().send(*args, **kwargs)

    agent = SlowQuestionAgent(settings)

    async with _graph(settings, store, agent) as runner:
        run, executing = await _execute_until_sending(
            store, runner, agent, "Ask me something first"
        )
        await store.request_cancel(run.id)

        await asyncio.wait_for(executing, timeout=15)

        await status_of(store, run.id, RunStatus.CANCELLED)
        # The graph reached its question, but the run is cancelled instead of
        # parked in needs_input with a pending interrupt.
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        assert agent.closed_runs == [run.id]


# ── the gate's rebase onto the latest selected base ─────────────────────────


@dataclass
class _ScriptedRun:
    """A run driven through scripted rebases, with the parts tests inspect."""

    run_id: str
    store: Store
    provider: ScriptedRebaseProvider
    agent: FakeAgent
    orchestrator: FakeOrchestratorAgent
    gate: FakeGate


async def _drive_scripted(
    settings: Settings, rebases=(), continues=(), gate=None, fail_stages=None
) -> _ScriptedRun:
    """`_drive` over a scripted provider; the gate records unless one is given."""
    store = await new_store(settings)
    provider = _scripted(settings)
    provider.rebases = list(rebases)
    provider.continues = list(continues)
    agent = FakeAgent(settings, ask=False)
    orchestrator = FakeOrchestratorAgent(settings)
    gate = gate or RecordingGate(settings, provider.order, fail_stages=fail_stages)
    run_id = await _drive(settings, store, agent, gate, orchestrator=orchestrator)
    return _ScriptedRun(run_id, store, provider, agent, orchestrator, gate)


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
    GATE_CHECKS[:] = checks
    store = await new_store(settings)
    provider = _scripted(settings)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(
        settings,
        store,
        FakeAgent(settings, ask=False),
        gate,
        quality_gate=_QualityGate(provider.order),
    )

    await status_of(store, run_id, RunStatus.SUCCEEDED)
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


async def test_quality_findings_are_relayed_in_one_file_per_role(settings: Settings) -> None:
    findings = [
        _quality_finding("tests/test_greeting.py", "in_first_test"),
        _quality_finding("src/demo/greeting.py", "in_first_source"),
        _quality_finding("tests/test_other.py", "in_second_test"),
        _quality_finding("src/demo/other.py", "in_second_source"),
    ]
    settings.attempts = 2
    store = await new_store(settings)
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
    tester, implementer = report["test-files"], report["source-files"]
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
    store = await new_store(settings)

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
    assert "too_complex" in reports[0]["source-files"]
    (pending,) = await store.list_interrupts(run_id, InterruptStatus.PENDING)
    assert pending.kind is InterruptKind.ESCALATION
    assert pending.payload["choices"] == ["Continue", "Cancel"]
    assert pending.payload["destructive"] == ["Cancel"]
    assert "source-files: 1 finding(s)" in (pending.body or "")


async def test_quality_and_checks_share_the_attempt_counter(settings: Settings) -> None:
    failed = QualityOutcome([_quality_finding("app.py", "too_complex")])
    order: list[str] = []
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    store = await new_store(settings)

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
    GATE_CHECKS[:] = [
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")
    ]
    settings.attempts = 2
    store = await new_store(settings)

    # The one failed test round stays below the limit only if passes are free.
    run_id = await _drive(
        settings,
        store,
        FakeAgent(settings, ask=False),
        RecordingGate(settings, order, fail_stages={"prepush": 1}),
        quality_gate=_QualityGate(order),
    )

    assert order == ["quality", "gate:prepush", "quality", "gate:prepush"]
    await status_of(store, run_id, RunStatus.SUCCEEDED)
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_verification_resume_runs_quality_before_tests(settings: Settings) -> None:
    order: list[str] = []
    quality = _QualityGate(order, [QualityOutcome([_quality_finding("app.py", "too_complex")])])
    agent = FakeAgent(settings, ask=False)
    GATE_CHECKS[:] = [
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")
    ]
    settings.attempts = 1
    gate = RecordingGate(settings, order)

    async with _started(
        settings, agent, "Resume the quality gate", gate=gate, quality_gate=quality
    ) as (store, runner, run):
        await _cancel(store, runner, run.id)

        order.clear()
        rounds_before = len(agent.sent_runs)
        events_before = len(await store.list_events(run.id))
        await _resume_verification(store, runner, run.id)

    assert order == ["quality", "gate:prepush"]
    assert len(agent.sent_runs) == rounds_before
    resumed_events = (await store.list_events(run.id))[events_before:]
    assert _gate_events(resumed_events, "quality")
    await status_of(store, run.id, RunStatus.SUCCEEDED)


async def test_every_gate_round_is_kept_and_state_only_names_it(settings: Settings) -> None:
    failed = QualityOutcome(
        [_quality_finding("app.py", f"marker_{i}_", line=i + 1) for i in range(2000)]
    )
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    agent = FakeAgent(settings, ask=False)
    quality = _QualityGate([], [failed])

    async with _started(
        settings, agent, "Keep the report", gate=FakeGate(settings), quality_gate=quality
    ) as (store, runner, run):
        state = await _state(runner, run.id)
        assert state["check_report"] == "0002-quality"
        assert "marker_" not in repr({**state, "quality_findings": None})
        assert await _answer(store, runner, run.id, "Continue") is RunStatus.SUCCEEDED

    workspace = settings.workspaces_dir / run.id
    rounds = list_rounds(workspace)
    assert [(item.gate, item.passed) for item in rounds] == [
        ("checks", True),
        ("quality", False),
        ("checks", True),
        ("quality", True),
    ]
    text = "".join(read_output(workspace, rounds[1], step) for step in rounds[1].steps)
    assert all(f"marker_{i}_" in text for i in range(2000))


async def test_a_quality_gate_that_cannot_run_asks_the_user_uncounted(
    settings: Settings,
) -> None:
    broken = QualityOutcome([], unavailable=True, error="analyzer crashed")
    gate = _QualityGate([], [broken, broken])
    orchestrator = FakeOrchestratorAgent(settings)
    agent = FakeAgent(settings, ask=False)
    async with _started(
        settings, agent, "Add a helper", orchestrator=orchestrator, quality_gate=gate
    ) as (store, runner, run):
        pending = await _escalation(store, run.id, "unavailable")
        assert "analyzer crashed" in (pending.body or "")
        assert not (await _state(runner, run.id)).get("attempts")

        assert await _answer(store, runner, run.id, "Try again") is RunStatus.NEEDS_INPUT
        assert await _answer(store, runner, run.id, "Try again") is RunStatus.SUCCEEDED
        assert not (await _state(runner, run.id)).get("attempts")
        assert not any(orchestrator.sent_reports)


async def test_rebase_runs_before_both_gates_on_every_round(
    settings: Settings,
) -> None:
    """Fetch/rebase once per round, then run checks and tests in order.

    The single post-commit move lands before `GateRunner.run` on every round,
    including fix rounds: both gates judge the same rebased commit, and no
    check ever runs while a move is unfinished.
    """
    GATE_CHECKS[:] = [
        CheckSpec(name="static", command="make lint"),
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
    ]
    settings.attempts = 3  # authorize both failed gate rounds
    ran = await _drive_scripted(settings, fail_stages={"precommit": 1, "prepush": 1})
    store, run_id, provider, agent = ran.store, ran.run_id, ran.provider, ran.agent

    await status_of(store, run_id, RunStatus.SUCCEEDED)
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
    GATE_CHECKS[:] = [
        CheckSpec(name="static", command="make lint"),
        CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
    ]
    settings.attempts = 3  # one gate failure + one conflict round must stay below the bound
    # Round 1 moves cleanly and the checks fail; the fix round's move stops
    # with a conflict; the push round moves cleanly again.
    ran = await _drive_scripted(
        settings,
        rebases=[RebaseResult(status="noop"), _conflict_step, RebaseResult(status="noop")],
        continues=[RebaseResult(status="complete", base_branch="main")],
        fail_stages={"precommit": 1},
    )
    store, run_id, provider = ran.store, ran.run_id, ran.provider
    agent, orchestrator = ran.agent, ran.orchestrator

    await status_of(store, run_id, RunStatus.SUCCEEDED)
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
    _assert_both_sides_kept(settings.workspaces_dir / run_id)
    # Conflicts produce no human interrupt — the run simply finished.
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    _assert_conflict_messages(await store.list_events(run_id))


def _assert_both_sides_kept(workspace: Path) -> None:
    # The marked file was resolved in place: markers gone, both sides kept.
    readme = (workspace / "README.md").read_text(encoding="utf-8")
    assert "<<<<<<<" not in readme
    assert "The agent's line." in readme
    assert "The upstream line." in readme


def _assert_conflict_messages(events) -> None:
    messages = [event.message or "" for event in events]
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
    GATE_CHECKS[:] = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    # Only the test stage has checks, so it is the gate that actually runs.
    ran = await _drive_scripted(
        settings,
        rebases=[_conflict_step],
        continues=[RebaseResult(status="complete", base_branch="main")],
    )
    store, run_id, provider = ran.store, ran.run_id, ran.provider
    agent, orchestrator = ran.agent, ran.orchestrator

    await status_of(store, run_id, RunStatus.SUCCEEDED)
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 3
    ran = await _drive_scripted(
        settings,
        rebases=[_conflict_step],
        continues=[RebaseResult(status="complete", base_branch="main")],
        gate=FakeGate(settings, fail_times=1),
    )
    store, run_id, agent, orchestrator = ran.store, ran.run_id, ran.agent, ran.orchestrator

    await status_of(store, run_id, RunStatus.SUCCEEDED)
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    ran = await _drive_scripted(settings, rebases=[_conflict_step], continues=[_UNRESOLVED])
    store, run_id, provider, gate = ran.store, ran.run_id, ran.provider, ran.gate
    agent, orchestrator = ran.agent, ran.orchestrator

    await status_of(store, run_id, RunStatus.NEEDS_INPUT)
    pending = await _escalation(store, run_id, "conflicts")
    assert "Rebase conflicts keep recurring" in (pending.title or "")
    assert "2 attempt(s)" in (pending.body or "")
    assert "README.md" in (pending.body or "")
    assert "whole conflict hunk" in (pending.body or "")
    conflicts = [report for report in orchestrator.sent_conflicts if report]
    assert len(conflicts) == 1
    assert [report for report in agent.sent_conflicts if report] == []
    assert provider.order == ["rebase", "continue"]
    assert "gate:precommit" not in provider.order

    async with _graph(settings, store, agent, gate=gate, orchestrator=orchestrator) as runner:
        await _cancel(store, runner, run_id)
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
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]

    orchestrator = _QuestioningOrchestrator(
        settings,
        lambda request: request.conflict_report,
        "Which agent should resolve the rebase conflict?",
    )
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)
    answer = "The implementer resolves the source conflict"

    async with _paused(
        settings, agent, "Add a scripted helper", orchestrator=orchestrator, gate=gate
    ) as (store, runner, run):
        pending = await _clarify(store, run.id, "orchestrator")
        assert "Which agent should resolve" in (pending.body or "")

        await store.answer_interrupt(run.id, pending.id, answer)
        assert (await _execute_next(store, runner)).resume is True

        await status_of(store, run.id, RunStatus.SUCCEEDED)
        assert provider.order == ["rebase", "continue", "gate:precommit"]
        assert [report for report in agent.sent_conflicts if report] == []
        assert [report for report in orchestrator.sent_conflicts if report]
        assert agent.sent_answers == [None, None]
        assert orchestrator.sent_answers.count(answer) == 1


def _mixed_conflict(workspace: Path) -> RebaseResult:
    _conflict_step(workspace)  # the same conflicted README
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


async def test_mixed_rebase_conflicts_go_to_both_delegates_in_sequence(
    settings: Settings,
) -> None:
    """A conflict spanning both views is delegated to the tester, then the
    implementer, before the rebase continues and the gates run."""

    def _source_conflict(workspace: Path) -> RebaseResult:  # noqa: ARG001
        return _UNRESOLVED

    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 3  # two sequential conflict delegations
    store = await new_store(settings)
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

    await status_of(store, run_id, RunStatus.SUCCEEDED)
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

    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    ran = await _drive_scripted(settings, rebases=[_failing])
    store, run_id, provider, agent = ran.store, ran.run_id, ran.provider, ran.agent

    failed = await status_of(store, run_id, RunStatus.FAILED)
    assert "the base branch 'gone' does not exist" in (failed.error or "")
    assert provider.order == ["rebase"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    assert agent.closed_runs == [run_id]


def _upstream_lands(workspace: Path) -> RebaseResult:
    """Land an upstream commit and replay the run commit onto it, in real git."""
    base = _git("rev-parse", "HEAD~1", cwd=workspace)
    _git("checkout", "--quiet", "-b", "of-upstream", base, cwd=workspace)
    (workspace / "upstream.txt").write_text("upstream change\n", encoding="utf-8")
    _git("add", "upstream.txt", cwd=workspace)
    _git("commit", "--quiet", "-m", "Upstream change", cwd=workspace)
    tip = _git("rev-parse", "HEAD", cwd=workspace)
    _git("checkout", "--quiet", "main", cwd=workspace)
    _git("rebase", "--quiet", "--onto", "of-upstream", base, cwd=workspace)
    head = _git("rev-parse", "HEAD", cwd=workspace)
    return RebaseResult(status="complete", base_branch="main", base_sha=tip, head_sha=head)


async def test_checks_stage_rebase_move_is_reflected_in_the_diff(
    settings: Settings,
) -> None:
    """A base that moves before the gates shows up in the stored/API diff.

    The upstream lands and the run commit is replayed onto it; the rebased
    run diffs from the moved base, so the upstream file is part of the base —
    not part of the run's change.
    """

    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    ran = await _drive_scripted(settings, rebases=[_upstream_lands])
    store, run_id = ran.store, ran.run_id

    finished = await status_of(store, run_id, RunStatus.SUCCEEDED)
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

    saw: dict[str, str] = {}

    def _upstream_replay(workspace: Path) -> RebaseResult:
        moved = _upstream_lands(workspace)
        saw.update(base=moved.base_sha, head=moved.head_sha)
        return moved

    GATE_CHECKS[:] = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    ran = await _drive_scripted(settings, rebases=[_upstream_replay])
    store, run_id = ran.store, ran.run_id

    finished = await status_of(store, run_id, RunStatus.SUCCEEDED)
    events = await store.list_events(run_id)
    committed = next(
        event
        for event in events
        if event.type == "phase.finished" and event.data.get("phase") == "commit"
    )
    stale = committed.data["commit_sha"]

    # The recorded commit follows the rewritten head, and the base follows
    # the upstream tip the run was moved onto.
    assert finished.commit_sha == saw["head"]
    assert finished.commit_sha != stale
    assert finished.base_sha == saw["base"]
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
    assert artifacts[0].data["commit_sha"] == saw["head"]
    assert "upstream.txt" not in artifacts[0].data["files"]
    assert "src/demo/factory_report.py" in artifacts[0].data["files"]


@pytest.mark.parametrize("failing", ["precommit", "prepush"])
async def test_a_round_with_fewer_problems_is_no_attempt(
    settings: Settings, failing: str
) -> None:
    """Three attempts are allowed; the seven failed rounds hold only two."""
    GATE_CHECKS[:] = [CheckSpec(name="tests", command="pytest", stage=failing)]
    settings.attempts = 3
    gate = _ShrinkingGate([9, 5, 4, 2, 2, 1])

    async with _started(
        settings, FakeAgent(settings, ask=False), "Get better", gate=gate
    ) as (store, runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        state = await _state(runner, run.id)
        assert state["attempts"] == 2
        assert state["fewest_problems"] == {_PHASES[failing]: 1}


class _ShrinkingGate:
    """Fails with the given numbers of failed tests, one round after the other."""

    def __init__(self, failed: list[int]) -> None:
        self.failed = failed

    async def run(self, workspace: Path, checks: list[CheckSpec], **options) -> GateOutcome:  # noqa: ARG002
        failed = self.failed.pop(0) if self.failed else 0
        counts = TestCounts(total=20, failed=failed, skipped=0)
        return GateOutcome(
            [CheckResult(checks[0].name, "pytest", passed=not failed, output="", tests=counts)]
        )


_PHASES = {"precommit": "checks", "prepush": "tests"}


async def test_the_projects_own_files_decide_what_the_gates_run(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openfactory.automation.graph.project_checks", project_checks)
    async with _started(
        settings, FakeAgent(settings, ask=False), "Add a helper", gate=FakeGate(settings)
    ) as (store, _runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        started = [
            event.data["checks"]
            for event in await store.list_events(run.id)
            if event.type == "phase.started" and event.data.get("checks")
        ]
        assert started == [["demo-ruff"], ["demo-pytest"]]


class _DockerDownGate:
    """A gate that Docker cannot run until someone repairs it."""

    repaired = False

    async def run(self, workspace, checks, **options) -> GateOutcome:  # noqa: ARG002
        assert {"run_id", "emit"} <= options.keys()
        if not self.repaired:
            failure = CheckResult("docker", "docker", passed=False, output="no daemon")
            return GateOutcome([failure], unavailable=True)
        return GateOutcome([CheckResult(c.name, c.command, passed=True, output="") for c in checks])


async def _until_paused(settings: Settings, gate, orchestrator, checkpointer):
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    store = await new_store(settings)
    runner = GraphRunner(
        settings,
        store,
        EventRecorder(store, EventBus()),
        FakeAgent(settings, ask=False),
        checkpointer,
        orchestrator=orchestrator,
        gate=gate,
    )
    run = await _start(store, runner, "Add a helper")
    return store, runner, run.id


async def _answer(store: Store, runner: GraphRunner, run_id: str, choice: str) -> RunStatus:
    pending = await _pending(store, run_id)
    await store.answer_interrupt(run_id, pending[0].id, choice)
    await _execute_next(store, runner)
    run = await store.get_run(run_id)
    assert run is not None
    return run.status


async def test_checks_docker_cannot_run_ask_the_user_not_the_agents(settings: Settings) -> None:
    gate = _DockerDownGate()
    orchestrator = FakeOrchestratorAgent(settings)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        store, runner, run_id = await _until_paused(settings, gate, orchestrator, checkpointer)

        pending = await _escalation(store, run_id, "unavailable")
        assert pending.payload["choices"] == ["Try again", "Cancel"]
        assert "no daemon" in (pending.body or "")
        assert not (await _state(runner, run_id)).get("attempts")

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
    store = await new_store(settings)
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings)

    async with _graph(
        settings, store, agent, implementation_reviewer=implementation_reviewer
    ) as runner:
        run = await store.create_run(RunCreate(task=_TASK, repo="owner/name"))
        await _execute_next(store, runner)

        finished = await status_of(store, run.id, RunStatus.SUCCEEDED)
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
    feedback = {
        "tester": "none",
        "implementer": "Cover the report module's error behavior in the change.",
    }

    async with _rejected_once(settings, feedback) as (store, runner, run, roles):
        orchestrator, tester, agent = roles
        events = await store.list_events(run.id)
        _assert_rejection_relayed_through_the_gates(_phase_order(events))

        # The rejection event names the sections; the orchestrator alone
        # received them, and chose the implementer with its own brief.
        rejected = _rejections(events)
        assert rejected[0].data["feedback"]["implementer"] == (
            "Cover the report module's error behavior in the change."
        )
        assert len([s for s in orchestrator.sent_feedback if s]) == 1
        assert orchestrator.decisions[-2]["role"] == "implementer"
        assert orchestrator.decisions[-1]["role"] == "commit"
        assert tester.sent_feedback == [None]
        assert agent.sent_feedback == [None, None]
        assert agent.sent_briefs[-1] == orchestrator.decisions[-2]["brief"]

        await _assert_approved_after_one_rejection(runner, run.id)


def _assert_rejection_relayed_through_the_gates(order: list[str]) -> None:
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


def _rejections(events) -> list:
    return [
        event
        for event in events
        if event.type == "phase.finished"
        and event.data.get("phase") == "implementation_reviewer"
        and event.data.get("approved") is False
    ]


async def _assert_approved_after_one_rejection(runner: GraphRunner, run_id: str) -> None:
    # The rejection counted as one failed round; the approval spent the
    # feedback and brief, and nothing after it failed a gate.
    values = await _state(runner, run_id)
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
    feedback = {
        "tester": "The tests must pin the summary's exact wording.",
        "implementer": "none",
    }

    async with _rejected_once(settings, feedback) as (store, _runner, run, roles):
        orchestrator, tester, agent = roles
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
    agent = FakeAgent(settings, ask=False)

    orchestrator = _QuestioningOrchestrator(
        settings,
        lambda request: request.review_feedback and not request.answer,
        "Which agent should answer the rejection?",
    )
    implementation_reviewer = FakeImplementationReviewerAgent(settings, script=[{"approved": False}])
    answer = "Have the implementer address it"

    async with _paused(
        settings,
        agent,
        orchestrator=orchestrator,
        implementation_reviewer=implementation_reviewer,
    ) as (store, runner, run):
        pending = await _clarify(store, run.id, "orchestrator")

        await store.answer_interrupt(run.id, pending.id, answer)
        assert (await _execute_next(store, runner)).resume is True

        await status_of(store, run.id, RunStatus.SUCCEEDED)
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
    store = await new_store(settings)

    # The all-`none` rejection: no agent is owed a round, so there is
    # nothing to amend and nothing to re-run.
    blank = _rejecting_reviewer(settings, {"tester": "none", "implementer": "none"})
    async with _graph(
        settings, store, FakeAgent(settings, ask=False), implementation_reviewer=blank
    ) as runner:
        run = await _start(store, runner)

        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        pending = await _escalation(store, run.id, "protocol_breach")
        assert "at least one feedback section must be actionable" in (pending.body or "")
        # The correction rides its own inbox section (ADR 0033), never the
        # human's answer channel.
        _assert_corrected_once(blank, "at least one feedback section must be actionable")
        order = _phase_order(await store.list_events(run.id))
        assert order[-1] == "escalation"

    # The missing-section rejection: the feedback shape the relay
    # cannot route escalates the same way, naming the section.
    lopsided = _rejecting_reviewer(settings, {"implementer": "Fix the summary's wording."})
    async with _graph(
        settings, store, FakeAgent(settings, ask=False), implementation_reviewer=lopsided
    ) as second_runner:
        second = await store.create_run(RunCreate(task="Add a report"))
        assert (await _execute_next(store, second_runner)).id == second.id

        await status_of(store, second.id, RunStatus.NEEDS_INPUT)
        pending_again = await _escalation(store, second.id, "protocol_breach")
        assert "'tester' and an 'implementer' section" in (pending_again.body or "")
        assert "none" in (pending_again.body or "")


def _rejecting_reviewer(settings: Settings, feedback: dict):
    """A reviewer whose two rounds (first and correction) reject identically."""
    return FakeImplementationReviewerAgent(
        settings, script=[{"approved": False, "feedback": feedback}] * 2
    )


class _VerdictlessReviewer(FakeImplementationReviewerAgent):
    """An implementation reviewer whose round ends without the protocol's verdict."""

    async def send(self, *, request, emit):  # noqa: ARG002
        inp = request.for_role(self.agent)
        self.sent_answers.append(inp.answer)
        self.sent_corrections.append(inp.correction)
        return malformed_result(
            {"agent": "implementation_reviewer"},
            agent=AgentRole.IMPLEMENTATION_REVIEWER,
            summary="I read the change.",
        )


async def test_a_verdict_without_its_shape_escalates_instead_of_failing(
    settings: Settings,
) -> None:
    """A done round without the protocol's verdict never fails the run.

    The verdict is binary and shaped: a round that ends done but carries
    no `approved` boolean is a result-protocol breach, corrected once in
    the implementation reviewer's session and then handed to the human rather than
    guessing what the implementation reviewer meant.
    """
    implementation_reviewer = _VerdictlessReviewer(settings)
    agent = FakeAgent(settings, ask=False)

    async with _paused(
        settings, agent, implementation_reviewer=implementation_reviewer
    ) as (store, _runner, run):
        pending = await _escalation(store, run.id, "protocol_breach")
        assert "no usable verdict" in (pending.body or "")
        # The correction rides its own inbox section, never the answer.
        _assert_corrected_once(implementation_reviewer, "no usable verdict")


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

    agent = FakeAgent(settings, ask=False)

    async with _started(
        settings, agent, orchestrator=orchestrator
    ) as (store, runner, run):
        # The correction answered the breach: no interrupt exists, the run
        # ran on through the whole relay chain, and the first round's task
        # context reached the correction round.
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        assert orchestrator.sent_answers[0] is None
        assert "no usable delegate decision" in (orchestrator.sent_corrections[1] or "")
        assert orchestrator.sent_corrections[0] is None
        assert orchestrator.sent_tasks[0] == orchestrator.sent_tasks[1]
        assert (await _state(runner, run.id)).get("protocol_breach") is None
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
    implementation_reviewer = _VerdictlessReviewer(settings)
    agent = FakeAgent(settings, ask=False)

    async with _started(
        settings, agent, implementation_reviewer=implementation_reviewer
    ) as (store, runner, run):
        pending = await _escalation(store, run.id, "protocol_breach")
        assert pending.payload.get("prompt") is True
        values = await _state(runner, run.id)
        assert values.get("protocol_breach") is not None
        assert values.get("attempts", 0) == 0

        # Continue with a note: only the flag clears, the note reaches the
        # implementation reviewer's next round — and rides along inside the correction
        # round that follows, never replacing the human's guidance — and
        # the implementation reviewer breaches again, right back to the human, still with
        # nothing counted.
        note = "Approve only if the diff matches the task; otherwise reject."
        await store.answer_interrupt(run.id, pending.id, "Continue", prompt=note)
        rounds_before = len(implementation_reviewer.sent_answers)
        await _execute_next(store, runner)

        await _escalation(store, run.id, "protocol_breach")
        _assert_note_survived_correction(implementation_reviewer, note, rounds_before)
        assert (await _state(runner, run.id)).get("attempts", 0) == 0
        order = _phase_order(await store.list_events(run.id))
        assert order[-1] == "escalation"
        assert order[-2] == "implementation_reviewer"

        await _cancel(store, runner, run.id)


def _assert_note_survived_correction(reviewer, note: str, rounds_before: int) -> None:
    resumed_answers = reviewer.sent_answers[rounds_before:]
    assert len(resumed_answers) == 2
    assert note in (resumed_answers[0] or "")
    assert note in (resumed_answers[1] or "")
    resumed_corrections = reviewer.sent_corrections[rounds_before:]
    # The note keeps riding the answer while the breach text rides the
    # correction section of the same inbox — the human's guidance is
    # never replaced by the factory's.
    assert len(resumed_corrections) == 2
    assert "no usable verdict" in (resumed_corrections[1] or "")
    assert resumed_corrections[0] is None
    assert all(note not in (answer or "") for answer in reviewer.sent_answers[:rounds_before])


async def test_an_implementation_reviewer_question_returns_to_its_asker(settings: Settings) -> None:
    """The implementation reviewer asks through the shared clarify; asking is not rejecting.

    The question pauses the run tagged with its routing — the implementation reviewer
    asked, the answer returns to `implementation_reviewer` — and the resumed round
    delivers the answer to the implementation reviewer's own session alone. No feedback
    section exists, the failure count stands still, and the second round
    judges with the answer in context before approving.
    """
    agent = FakeAgent(settings, ask=False)
    implementation_reviewer = FakeImplementationReviewerAgent(settings, ask=True)
    answer = (
        "No — the fixture's own tests are the connector's contract; judge "
        "the run's diff alone."
    )

    async with _paused(
        settings, agent, implementation_reviewer=implementation_reviewer
    ) as (store, runner, run):
        # The clarify payload routes the answer: who asked, and which node
        # the answer returns to.
        pending = await _clarify(store, run.id, "implementation_reviewer")

        # Asking counted as nothing: no verdict, no feedback, no failed
        # round — the keys the rejection would have written were never
        # written at all.
        values = await _state(runner, run.id)
        assert values["question_agent"] == "implementation_reviewer"
        assert values.get("attempts", 0) == 0
        assert values.get("review_feedback") is None
        assert values.get("delegate") is None

        await store.answer_interrupt(run.id, pending.id, answer)
        assert (await _execute_next(store, runner)).resume is True

        await status_of(store, run.id, RunStatus.SUCCEEDED)

        # The answer returned to the implementation reviewer's own session: the same fake
        # session judged twice, the second round with the answer in it,
        # and the routing is spent once the verdict lands.
        assert implementation_reviewer.sent_runs == [run.id, run.id]
        assert implementation_reviewer.sent_answers == [None, answer]
        assert agent.closed_runs == [run.id]

        order = _phase_order(await store.list_events(run.id))
        assert order.count("implementation_reviewer") == 2
        assert order[-1] == "done"
        values = await _state(runner, run.id)
        assert values["review_approved"] is True
        assert values.get("attempts", 0) == 0


async def test_the_implementation_reviewer_sees_what_the_human_answered_every_agent(
    settings: Settings,
) -> None:
    """Every answer reaches the implementation reviewer: each agent's, and escalation notes."""
    settings = settings.model_copy(update={"attempts": 1})
    implementation_reviewer = FakeImplementationReviewerAgent(
        settings,
        script=[
            {"question": "Is the version pin enough?"},
            {"approved": False, "feedback": {"tester": "none", "implementer": "Pin it."}},
        ],
    )

    store = await new_store(settings)
    async with _graph(
        settings,
        store,
        FakeAgent(settings, ask=True),
        orchestrator=FakeOrchestratorAgent(settings, ask=True),
        tester=FakeTesterAgent(settings, ask=True),
        implementation_reviewer=implementation_reviewer,
    ) as runner:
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

        await status_of(store, run.id, RunStatus.SUCCEEDED)

    seen = [
        [(item.asker, item.question, item.answer) for item in answers]
        for answers in implementation_reviewer.sent_human_answers
    ]
    assert {asker for asker, _, _ in expected} == {
        "orchestrator", "implementation reviewer", "factory",
    }
    # The orchestrator's own question, and one it passed on for each delegate.
    assert len({question for _, question, _ in seen[0]}) >= 3
    # Oldest first, and complete by the last review.
    assert seen[-1] == expected
