"""Every step of a run has a numbered folder that says how it went."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from support import (
    GATE_CHECKS,
    graph_runner,
    new_plan_run,
    new_store,
    pending_interrupts,
    register_fakes,
)

from openfactory.activity import Activity
from openfactory.agents.base import AgentFailure, AgentSend, Violation
from openfactory.automation.nodes import send_round
from openfactory.checks import CheckResult, GateOutcome
from openfactory.config import Settings
from openfactory.factory_results import checks_result
from openfactory.messages import human_task
from openfactory.models import AgentRole, CheckSpec, ModelChoice, RunCreate, RunStatus
from openfactory.steps import ORDER, StepFolders
from openfactory.testing import (
    FakeAgent,
    FakeGate,
    FakeImplementationReviewerAgent,
    FakeOrchestratorAgent,
    FakePlannerAgent,
    FakePlanReviewerAgent,
    FakeTesterAgent,
)
from openfactory.testing.agents import (
    approval,
    commit_call,
    hand_in,
    plan_rejection,
    question_to_human,
)

MODEL = ModelChoice(account="claude-code", model="opus")

register_fakes()


def records(settings: Settings, run_id: str) -> dict[str, dict]:
    """Each step's folder name with its record, in order, without the human's order."""
    folders = sorted((settings.db_path.parent / "runs" / run_id).iterdir())
    return {
        folder.name: json.loads((folder / "step.json").read_text(encoding="utf-8"))
        for folder in folders
        if folder.name != "0000-human"
    }


@pytest.fixture
def settings(demo_settings) -> Settings:
    settings = demo_settings(pr_review=False, repo_connector="fixture", issue_tracker="fake")
    settings.ensure_dirs()
    return settings


@pytest.fixture
async def drive(settings: Settings):
    """A store, and a function that builds a runner with the given roles."""
    store = await new_store(settings)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:

        def runner(**roles):
            fakes = {
                "implementer": FakeAgent(settings, ask=False),
                "orchestrator": FakeOrchestratorAgent(settings),
                "tester": FakeTesterAgent(settings),
                "implementation_reviewer": FakeImplementationReviewerAgent(settings),
                "planner": FakePlannerAgent(settings, ask=False),
                "plan_reviewer": FakePlanReviewerAgent(settings),
            }
            return graph_runner(settings, store, checkpointer, **{**fakes, **roles})

        yield store, runner


async def _turn(store, runner) -> None:
    claimed = await store.claim_next()
    assert claimed is not None
    await runner.execute(claimed)


async def test_every_step_is_numbered_in_order(settings: Settings, drive) -> None:
    store, runner = drive
    run = await store.create_run(RunCreate(task="Add a report"))
    await _turn(store, runner())

    steps = records(settings, run.id)
    phases = [record["phase"] for record in steps.values()]
    assert list(steps) == [f"{number:04d}-{phase}" for number, phase in enumerate(phases, 1)]
    assert phases[:5] == ["prepare", "orchestrator", "tester", "orchestrator", "implementer"]
    assert phases[-1] == "done"
    assert {record["status"] for record in steps.values()} == {"done"}
    assert all(record["started_at"] <= record["ended_at"] for record in steps.values())
    # Nothing of it is in the project's copy, where it could be committed.
    assert not list((settings.workspaces_dir / run.id).rglob("step.json"))


async def test_a_waiting_step_keeps_its_number(settings: Settings, drive) -> None:
    store, runner = drive
    plan = runner()
    run = await new_plan_run(store)
    await _turn(store, plan)

    name, waiting = list(records(settings, run.id).items())[-1]
    assert name.endswith("-confirm")
    assert (waiting["status"], waiting["ended_at"], waiting["attempts"]) == ("waiting", None, [])
    assert store.steps.every(run.id)[-1].asks == "plan"

    (question,) = await pending_interrupts(store, run.id)
    await store.answer_interrupt(run.id, question.id, "File the issues")
    await _turn(store, plan)

    steps = records(settings, run.id)
    assert steps[name]["status"] == "done"
    assert steps[name]["started_at"] == waiting["started_at"]
    assert {step.asks for step in store.steps.every(run.id)} == {None}
    phases = [record["phase"] for record in steps.values()]
    assert phases == ["prepare", "interview", "plan_reviewer", "confirm", "file", "done"]


async def test_a_blocked_round_is_repeated_as_a_new_step(settings: Settings, drive) -> None:
    class Blocked(FakePlannerAgent):
        waited = False

        async def send(self, *, request, note):
            if self.waited:
                return await super().send(request=request, note=note)
            self.waited = True
            return AgentFailure(status="blocked", agent="planner", error="Out of allowance.")

    store, runner = drive
    plan = runner(planner=Blocked(settings, ask=False))
    run = await new_plan_run(store)
    await _turn(store, plan)
    (question,) = await pending_interrupts(store, run.id)
    await store.answer_interrupt(run.id, question.id, "Continue")
    await _turn(store, plan)

    steps = [(name, record["status"]) for name, record in records(settings, run.id).items()]
    assert steps[1:4] == [("0002-interview", "failed"), ("0003-ask", "done"), ("0004-interview", "done")]


async def test_a_failed_run_ends_in_a_failed_step(settings: Settings, drive) -> None:
    class Broken(FakePlannerAgent):
        async def send(self, *, request, note):  # noqa: ARG002
            store.steps.begin_attempt(request.run_id, MODEL)
            raise RuntimeError("no answer")

    store, runner = drive
    run = await new_plan_run(store)
    await _turn(store, runner(planner=Broken(settings)))

    assert (await store.get_run(run.id)).status is RunStatus.FAILED
    steps = records(settings, run.id)
    assert [record["status"] for record in steps.values()] == ["done", "failed"]
    (attempt,) = steps["0002-interview"]["attempts"]
    assert attempt["outcome"] == "interrupted"
    assert attempt["ended_at"] is not None


@pytest.mark.parametrize("answer", [None, "Cancel"])
async def test_a_cancelled_run_leaves_no_open_step(settings: Settings, drive, answer) -> None:
    """Cancelled from outside, or as the answer to a waiting step."""
    store, runner = drive
    reviewer = FakePlanReviewerAgent(settings, script=[plan_rejection("Not yet")] * 9)
    settings.attempts = 1
    plan = runner(plan_reviewer=reviewer)
    run = await new_plan_run(store)
    await _turn(store, plan)
    (question,) = await pending_interrupts(store, run.id)
    if answer is None:
        await store.request_cancel(run.id)
    else:
        await store.answer_interrupt(run.id, question.id, answer)
        await _turn(store, plan)

    assert (await store.get_run(run.id)).status is RunStatus.CANCELLED
    statuses = [record["status"] for record in records(settings, run.id).values()]
    assert statuses == [*["done"] * (len(statuses) - 1), "cancelled"]


async def test_a_restart_closes_the_step_it_interrupted(settings: Settings) -> None:
    store = await new_store(settings)
    run = await store.create_run(RunCreate(task="Add a report"))
    await store.claim_next()
    store.steps.begin(run.id, "prepare")
    store.steps.begin_attempt(run.id, MODEL)

    assert await (await new_store(settings)).fail_stale_running() == 1

    (record,) = records(settings, run.id).values()
    assert record["status"] == "failed"
    assert [attempt["outcome"] for attempt in record["attempts"]] == ["interrupted"]


async def test_an_invalid_message_is_an_attempt_of_its_own(settings: Settings) -> None:
    """Also when the agent's tool accepted it and only the run's state speaks against it."""
    store = await new_store(settings)
    store.steps.begin("run_1", "plan_reviewer")

    class Reviewer(FakePlanReviewerAgent):
        async def send(self, *, request, note):
            store.steps.begin_attempt(request.run_id, MODEL)
            result = await super().send(request=request, note=note)
            store.steps.end_attempt(request.run_id, "ok")
            return result

    def judge(message) -> list[Violation]:
        return [Violation(message="status: not now")] if message.status == "ok" else []

    async def note(*args) -> None:
        pass

    reviewer = Reviewer(settings, script=[approval(), plan_rejection("Too vague")])
    request = AgentSend(workspace=settings.workspaces_dir, run_id="run_1")
    result = await send_round(
        reviewer, note, steps=store.steps, request=request, judge=judge
    )

    assert result.status == "failed"
    assert reviewer.sent_corrections == [None, "status: not now"]
    attempts = records(settings, "run_1")["0001-plan_reviewer"]["attempts"]
    assert [attempt["outcome"] for attempt in attempts] == ["invalid_result", "ok"]


async def test_messages_lie_in_the_step_that_wrote_them(settings: Settings, drive) -> None:
    """One file each; who was given it only names it."""
    store, runner = drive
    reviewer = FakePlanReviewerAgent(settings, script=[plan_rejection("Too vague")])
    run = await new_plan_run(store)
    await _turn(store, runner(plan_reviewer=reviewer))

    received = {name: record["received"] for name, record in records(settings, run.id).items()}
    assert received == {
        "0001-prepare": [],
        "0002-interview": [ORDER],
        "0003-plan_reviewer": [ORDER, "0002-interview/out/plan.json"],
        "0004-interview": [ORDER, "0003-plan_reviewer/out/result.json"],
        "0005-plan_reviewer": [ORDER, "0004-interview/out/plan.json"],
        "0006-confirm": ["0004-interview/out/plan.json"],
    }
    root = settings.db_path.parent / "runs" / run.id
    written = {str(file.relative_to(root)) for file in root.glob("*/*/*")}
    assert written == {file for files in received.values() for file in files} | {
        "0001-prepare/out/result.json",
        "0005-plan_reviewer/out/result.json",
        "0006-confirm/out/question.json",
    }


def test_numbers_go_on_past_a_folder_without_a_record(tmp_path: Path) -> None:
    steps = StepFolders(tmp_path)
    steps.begin("run_1", "prepare")
    steps.end("run_1", "done")
    (tmp_path / "run_1" / "0002-tester").mkdir()
    steps.begin("run_1", "tester")
    steps.end("run_1", "done")
    steps.begin("run_1", "commit")
    assert sorted(path.name for path in (tmp_path / "run_1").iterdir()) == [
        "0001-prepare",
        "0002-tester",
        "0003-commit",
    ]


def _messages(settings: Settings, run_id: str) -> dict[str, dict]:
    """Every message of a run by its file, in order."""
    root = settings.db_path.parent / "runs" / run_id
    return {
        str(file.relative_to(root)): json.loads(file.read_text(encoding="utf-8"))
        for file in sorted(root.glob("*/out/*.json"))
    }


async def test_every_step_of_the_factory_leaves_its_result(
    settings: Settings, drive, gate_checks  # noqa: ARG001 - patches what the gates find
) -> None:
    GATE_CHECKS[:] = [CheckSpec(name="lint", command="make lint")]
    store, runner = drive
    run = await store.create_run(RunCreate(task="Add a report\n\nIt lists all runs."))
    await _turn(store, runner(gate=FakeGate(settings, fail_times=1)))

    messages = _messages(settings, run.id)
    assert messages[ORDER]["goal"] == "Add a report"
    assert messages[ORDER]["context"] == ["It lists all runs."]
    steps = records(settings, run.id)
    assert {file.split("/")[0] for file in messages} == {"0000-human", *steps}
    outcomes = [
        (steps[file.split("/")[0]]["phase"], message["status"])
        for file, message in messages.items()
        if message["from"] == "factory"
    ]
    assert outcomes == [
        ("prepare", "ok"),
        ("commit", "ok"),
        ("rebase", "skipped"),
        ("checks", "failed"),
        ("commit", "ok"),
        ("rebase", "skipped"),
        ("checks", "ok"),
        ("quality", "ok"),
        ("tests", "skipped"),
        ("done", "ok"),
    ]


async def test_what_a_step_left_is_given_to_the_next_and_kept_once(
    settings: Settings, drive, gate_checks  # noqa: ARG001 - patches what the gates find
) -> None:
    GATE_CHECKS[:] = [CheckSpec(name="lint", command="make lint")]
    store, runner = drive
    run = await store.create_run(RunCreate(task="Add a report"))
    await _turn(store, runner(gate=FakeGate(settings, fail_times=1)))

    steps = records(settings, run.id)
    failed = next(name for name in steps if name.endswith("-checks"))
    after = [name for name in steps if name > failed]
    log = f"{failed}/out/01-lint.log"
    assert steps[after[0]]["received"] == [ORDER, f"{failed}/out/result.json", log]
    # Only the orchestrator is given the output of a gate.
    assert {steps[name]["phase"] for name in steps if log in steps[name]["received"]} == {
        "orchestrator"
    }


async def test_the_reviewer_is_given_the_diff_of_the_last_commit(settings: Settings, drive) -> None:
    store, runner = drive
    run = await store.create_run(RunCreate(task="Add a report"))
    await _turn(store, runner())

    steps = records(settings, run.id)
    commit = next(name for name in steps if name.endswith("-commit"))
    review = next(name for name in steps if name.endswith("-implementation_reviewer"))
    assert steps[review]["received"] == [ORDER, f"{commit}/out/changes.diff"]
    assert "factory_report.py" in store.steps.text(run.id, f"{commit}/out/changes.diff")
    changes = store.steps.message(run.id, f"{commit}/out/result.json").changes
    assert ("src/demo/factory_report.py", "added") in [(c.path, c.change) for c in changes]
    # The project's copy holds none of it.
    assert not list((settings.workspaces_dir / run.id).rglob("*.log"))


async def test_what_the_human_is_asked_and_answers_is_kept(settings: Settings, drive) -> None:
    store, runner = drive
    reviewer = FakePlanReviewerAgent(settings, script=[plan_rejection("Not yet")])
    settings.attempts = 1
    plan = runner(planner=FakePlannerAgent(settings, ask=True), plan_reviewer=reviewer)
    run = await new_plan_run(store)
    for choice, remark in ((None, None), ("The demo", None), ("Continue", "Make it short")):
        if choice:
            (asked,) = await pending_interrupts(store, run.id)
            await store.answer_interrupt(run.id, asked.id, choice, prompt=remark)
        await _turn(store, plan)

    messages = _messages(settings, run.id)
    answers = {file: item for file, item in messages.items() if item["type"] == "answer"}
    assert [(item["question_step"], item["choice"], item["text"]) for item in answers.values()] == [
        (2, None, ["The demo"]),
        (6, "Continue", ["Make it short"]),
    ]
    # An agent's question lies in its own step, the factory's beside the answer.
    assert list(answers) == ["0003-ask/out/answer.json", "0006-escalation/out/answer.json"]
    question = messages["0006-escalation/out/question.json"]
    assert (question["from"], question["topic"]) == ("factory", "limit_reached")
    assert [option["choice"] for option in question["options"]] == ["Continue", "Cancel"]
    assert all(option["effect"] for option in question["options"])
    steps = records(settings, run.id)
    assert steps["0003-ask"]["received"] == ["0002-interview/out/question.json"]
    # The planner is given the answer, and what was asked.
    assert steps["0007-interview"]["received"][-2:] == [
        "0006-escalation/out/question.json",
        "0006-escalation/out/answer.json",
    ]


async def test_a_step_that_fails_says_why(settings: Settings, drive) -> None:
    class Broken(FakePlannerAgent):
        async def send(self, *, request, note):  # noqa: ARG002
            raise RuntimeError("the disk is full")

    store, runner = drive
    run = await new_plan_run(store)
    await _turn(store, runner(planner=Broken(settings)))

    result = _messages(settings, run.id)["0002-interview/out/result.json"]
    assert (result["from"], result["status"]) == ("factory", "unavailable")
    assert result["summary"] == ["the disk is full"]


async def test_the_api_serves_the_steps_their_activity_and_their_files(
    api_stack, api_client
) -> None:
    store = api_stack.store
    run = await store.create_run(RunCreate(task="Report"))
    url = f"/api/runs/{run.id}"
    assert (await api_client.get(f"{url}/steps")).json() == []

    store.steps.order(run.id, human_task("Report"))
    failed = GateOutcome([CheckResult("unit", "pytest", "full output", exit_code=1)])
    store.steps.begin(run.id, "tests")
    for text in ("Running", "Failed"):
        store.steps.note(run.id, Activity(kind="action", text=text))
    store.steps.put(run.id, *checks_result(1, failed))
    store.steps.end(run.id, "done")

    order, tests = (await api_client.get(f"{url}/steps")).json()
    assert (order["number"], order["phase"], order["files"]) == (0, "human", [ORDER])
    # The step ran through, and what it found is something else.
    assert (tests["number"], tests["status"], tests["outcome"]) == (1, "done", "failed")
    assert tests["files"] == ["0001-tests/out/01-unit.log", "0001-tests/out/result.json"]

    activity = await api_client.get(f"{url}/steps/1/activity")
    assert [entry["text"] for entry in activity.json()] == ["Running", "Failed"]
    rest = await api_client.get(f"{url}/steps/1/activity?after=1")
    assert [entry["text"] for entry in rest.json()] == ["Failed"]
    assert (await api_client.get(f"{url}/steps/9/activity")).json() == []

    output = await api_client.get(f"{url}/files/0001-tests/out/01-unit.log")
    assert output.text == "full output\n"
    assert output.headers["content-type"].startswith("text/plain")

    for missing in (
        f"{url}/files/0001-tests/step.json",
        f"{url}/files/0001-tests/out/..%2Fstep.json",
        f"{url}/files/0001-tests/out/02-unit.log",
        "/api/runs/run_unknown/steps",
    ):
        assert (await api_client.get(missing)).status_code == 404


async def _say(store, runner, run_id: str, *answers: str) -> None:
    """Give each answer to the question that waits, and go on."""
    for text in answers:
        (asked,) = await pending_interrupts(store, run_id)
        await store.answer_interrupt(run_id, asked.id, text)
        await _turn(store, runner)


async def test_words_for_a_delegate_are_passed_on_before_the_commit(
    settings: Settings, drive
) -> None:
    """The orchestrator tries to commit first and has to correct itself."""

    class Hasty(FakeOrchestratorAgent):
        async def send(self, *, request, note):
            result = await super().send(request=request, note=note)
            if AgentRole.IMPLEMENTER in request.to_pass_on and not request.correction:
                return hand_in(self.agent, request, commit_call("Commit it"))
            return result

    store, runner = drive
    orchestrator = Hasty(settings, ask=True)
    graph = runner(orchestrator=orchestrator)
    run = await store.create_run(RunCreate(task="Add a report"))
    await _turn(store, graph)
    await _say(store, graph, run.id, "Yes. @implementer keep the old names.")

    assert (await store.get_run(run.id)).status is RunStatus.SUCCEEDED
    (refused,) = [text for text in orchestrator.sent_corrections if text]
    assert "the implementer does not know yet" in refused
    said = "0003-clarify/out/answer.json"
    given = [
        name.split("-")[1]
        for name, step in records(settings, run.id).items()
        if said in step["received"]
    ]
    # Afterwards only the reviewer reads it, as it reads everything the human said.
    assert given == ["orchestrator", "implementation_reviewer"]


async def test_nothing_is_published_while_words_wait(settings: Settings, drive) -> None:
    """The reviewer asks and approves; what the human said to the tester still gets there."""
    store, runner = drive
    reviewer = FakeImplementationReviewerAgent(settings, script=[question_to_human("Fine?")])
    graph = runner(implementation_reviewer=reviewer)
    run = await store.create_run(RunCreate(task="Add a report"))
    await _turn(store, graph)
    await _say(store, graph, run.id, "Yes. @tester, cover the empty report.")

    phases = [step["phase"] for step in records(settings, run.id).values()]
    after = phases[phases.index("clarify") + 1 :]
    assert after[:3] == ["implementation_reviewer", "orchestrator", "tester"]
    assert after[-2:] == ["implementation_reviewer", "done"]


async def test_words_for_the_planner_come_before_the_plan_is_shown(
    settings: Settings, drive
) -> None:
    store, runner = drive
    reviewer = FakePlanReviewerAgent(settings, script=[question_to_human("Which area?")])
    planner = FakePlannerAgent(settings, ask=False)
    run = await new_plan_run(store)
    graph = runner(planner=planner, plan_reviewer=reviewer)
    await _turn(store, graph)
    await _say(store, graph, run.id, "The demo. @planner use fewer steps. @tester is only text.")

    phases = [step["phase"] for step in records(settings, run.id).values()]
    assert phases[-5:] == ["ask", "plan_reviewer", "interview", "plan_reviewer", "confirm"]
