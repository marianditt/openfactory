"""Deterministic in-process agents for the test factory.

They need no model, no network, and no Docker, but exercise the same graph,
interrupt, commit, diff, and rebase-conflict paths as the real agents,
including their protocol (``send`` / ``close_run``). Production code never imports them; constructing
them requires ``Settings.testing``.
"""

from __future__ import annotations

import asyncio
import textwrap
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from ..agents.base import (
    DELEGATES,
    AgentResult,
    AgentSend,
    NoteFn,
    Violation,
    not_valid,
    refused,
)
from ..agents.tools import complete
from ..config import Settings
from ..layout import parse_layout
from ..messages import (
    Answer,
    Commit,
    InvalidMessage,
    Plan,
    Question,
    RemarkProblem,
    Result,
    Task,
)
from ..models import AgentRole
from ..steps import StepFolders, beside
from ..views import projected_paths

# What an agent hands in: the name of its tool, and the arguments of the call.
Call = tuple[str, dict]

# Seconds between two log lines, so a demo run can be watched.
PACE = 0.12


def _resolve_conflict_markers(text: str) -> str:
    """Collapse git conflict markers, keeping both sides' content lines.

    A deliberately crude but deterministic merge: the marker lines disappear
    while every content line from both sides survives, so the resolved file
    honors the original task's intent and the upstream intent at once — the
    same contract the real agent is prompted with.
    """
    resolved: list[str] = []
    in_conflict = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("<<<<<<<"):
            in_conflict = True
            continue
        if in_conflict and stripped.startswith("======="):
            continue
        if in_conflict and stripped.startswith(">>>>>>>"):
            in_conflict = False
            continue
        resolved.append(line)
    merged = "\n".join(resolved)
    return merged + "\n" if text.endswith("\n") else merged


def _conflicted_files(workspace: Path, *, tests: bool) -> list[str]:
    """The workspace paths carrying conflict markers inside this role's view."""
    found: list[str] = []
    for path in sorted(workspace.rglob("*")):
        if ".git" in path.parts or not path.is_file():
            continue
        rel = str(path.relative_to(workspace))
        is_test = rel.startswith("tests/")
        if is_test != tests:
            continue
        try:
            if "<<<<<<<" in path.read_text(encoding="utf-8", errors="replace"):
                found.append(rel)
        except OSError:
            continue
    return found


async def _resolve_visible_conflicts(
    workspace: Path, *, tests: bool, note: NoteFn
) -> Call | None:
    """Resolve marked files in this role's view, the way a delegate round does."""
    paths = _conflicted_files(workspace, tests=tests)
    if not paths:
        return None
    base = "the configured base branch"
    await note("message", f"A rebase onto {base} stopped with conflicts.")
    resolved: list[str] = []
    for path in paths:
        target = workspace / path
        text = target.read_text(encoding="utf-8", errors="replace")
        merged = _resolve_conflict_markers(text)
        if merged != text:
            target.write_text(merged, encoding="utf-8")
            resolved.append(path)
            await note("message", f"Resolved the conflict in {path}")
    await note("message", "Conflicts resolved; the rebase can continue.")
    return finished(f"Resolved the rebase conflicts onto {base}")


def hand_in(role: AgentRole, request: AgentSend, call: Call) -> AgentResult:
    """What the factory makes of a call, as it does for a real agent."""
    try:
        return complete(role, *call, request)
    except InvalidMessage as exc:
        return not_valid(role, exc)


def order_in(inp: AgentSend) -> str:
    """What the human wants from the run, as they wrote it."""
    (order,) = (
        item
        for item in inp.received.values()
        if isinstance(item, Task) and item.from_ == "human"
    )
    return "\n".join([order.goal, *order.context])


def answer_in(inp: AgentSend) -> str | None:
    """What the human said since the agent's last round."""
    said = [
        "\n".join(item.text) for item in inp.received.values() if isinstance(item, Answer)
    ]
    return "\n\n".join(said) or None


def conflict_in(inp: AgentSend) -> list[str] | None:
    """The files that a stopped rebase could not merge."""
    for item in inp.received.values():
        if isinstance(item, Result) and any(command.name == "rebase" for command in item.commands):
            return [problem.file for problem in item.problems]
    return None


def finished(summary: str) -> Call:
    """A delegate's result."""
    return "send_result", {"summary": summary, "problems": []}


def question(text: str) -> Call:
    """A delegate's question."""
    return "ask", {"text": text, "reason": "It changes what I do."}


def question_to_human(text: str) -> Call:
    return "ask", {**question(text)[1], "options": [], "recommendation": None}


def approval() -> Call:
    return "send_result", {"status": "ok", "summary": "Ready", "problems": []}


def rejection(feedback: dict[str, str]) -> Call:
    """A reviewer's rejection with one problem for each receiver in `feedback`."""
    problems = [
        {"for": receiver, "file": None, "line": None, "problem": text, "expected": "It is fixed."}
        for receiver, text in feedback.items()
    ]
    return "send_result", {"status": "failed", "summary": "Not ready", "problems": problems}


def plan_rejection(text: str) -> Call:
    """A plan reviewer's rejection, which is always for the planner."""
    name, given = rejection({"planner": text})
    return name, {**given, "problems": [_without(item, "for") for item in given["problems"]]}


def _without(given: dict, key: str) -> dict:
    return {name: value for name, value in given.items() if name != key}


def task_for(
    role: str, goal: str, context: str = "", problems: Iterable[str] = ()
) -> Call:
    return "send_task", {
        "to": role,
        "goal": goal,
        "context": context,
        "requirements": ["The goal is reached."],
        "interfaces": [],
        "problems": list(problems),
    }


# How the fake orchestrator marks its answer to a delegate's question.
_ANSWER_MARK = "Answer to your question: "


def _answer_in(task: Task | None) -> str | None:
    """The answer the orchestrator's task carries, if a question preceded it."""
    _, mark, answer = "\n".join(task.context if task else []).partition(_ANSWER_MARK)
    return answer if mark else None


def _report_module(task: str, answer: str | None) -> str:
    """The source of the module the fake implementer writes."""
    return textwrap.dedent(
        f'''\
        """Generated by OpenFactory.

        Task:
            {task.strip()}

        Clarification:
            {answer or "none"}

        This file is the deterministic test agent's output.
        """


        TASK = {task.strip()!r}
        ANSWER = {answer!r}


        def describe() -> str:
            """Return a short human-readable summary of this change."""
            return f"OpenFactory handled: {{TASK}}"
        '''
    )


class _FakeRole:
    """What every fake agent does the same way."""

    def __init__(self, settings: Settings, agent: AgentRole) -> None:
        if not settings.testing:
            raise RuntimeError(
                f"{type(self).__name__} belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production configuration."
            )
        self.settings = settings
        self.agent = agent
        self.sent_runs: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_corrections: list[str | None] = []

    def _record(self, inp: AgentSend) -> None:
        self.sent_runs.append(inp.run_id)
        self.sent_answers.append(answer_in(inp))
        self.sent_corrections.append(inp.correction)

    async def _log(self, note: NoteFn, message: str) -> None:
        await note("message", message)
        await asyncio.sleep(PACE)

    async def close_run(self, run_id: str) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)


def _assert_delegate_barrier(inp: AgentSend) -> None:
    """Gate results, conflicts, verdicts, the human's answers, and
    another delegate's result never reach a delegate's session."""
    assert all(isinstance(message, Task) for message in inp.received.values())


def _task_of(inp: AgentSend) -> Task | None:
    message = inp.message_from(AgentRole.ORCHESTRATOR)
    return message if isinstance(message, Task) else None


def _seen(workspace: Path, role: AgentRole) -> list[str]:
    """The files that the role's container would hold."""
    return projected_paths(workspace, parse_layout(workspace), role)


class _FakeDelegate(_FakeRole):
    """What the fake tester and implementer are both sent, kept for tests."""

    def __init__(
        self, settings: Settings, agent: AgentRole, ask: bool, rogue_files: list[str] | None
    ) -> None:
        super().__init__(settings, agent)
        self.ask = ask
        self.rogue_files = list(rogue_files or [])
        # The orchestrator's tasks, and the prompt behind the run.
        self.sent_orders: list[Task | None] = []
        self.sent_tasks: list[str] = []
        self.sent_views: list[list[str]] = []

    def _outside_view(self) -> AgentResult:
        """What the runner says when an agent also changed `rogue_files`."""
        violations = [
            Violation(rule="outside_view", file=file, message=f"{file}: this file is outside your view")
            for file in self.rogue_files
        ]
        return refused(self.agent, violations)

    def _record(self, inp: AgentSend) -> None:
        super()._record(inp)
        self.sent_orders.append(_task_of(inp))
        self.sent_tasks.append(order_in(inp))
        self.sent_views.append(_seen(inp.workspace, self.agent))


class FakeAgent(_FakeDelegate):
    """Deterministic implementer for the test factory.

    Writes its change for real — the graph derives the round's changed
    files from the workspace, never from what it hands in. `rogue_files` makes it write paths outside its
    view, so a test can drive the graph's view guard against actual file
    changes.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ask: bool = True,
        rogue_files: list[str] | None = None,
        agent: AgentRole = AgentRole.IMPLEMENTER,
    ) -> None:
        super().__init__(settings, agent, ask, rogue_files)

    async def send(self, *, request: AgentSend, note: NoteFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self._record(inp)
        await self._log(note, "Reading the repository and the task…")
        # A conflict round arrives as a task asking to resolve the marked
        # files in this role's view.
        _assert_delegate_barrier(inp)

        resolution = await _resolve_visible_conflicts(
            inp.workspace, tests=False, note=note
        )
        if resolution is not None:
            return hand_in(self.agent, inp, resolution)

        answer = _answer_in(_task_of(inp))
        if self.ask and not answer:
            await self._log(note, "I need one clarification before writing code.")
            return hand_in(
                self.agent, inp, question("Should I add a unit test for the new module?")
            )

        await self._log(note, "Applying the change…")
        if answer:
            await self._log(note, f"Using the answer: {answer}")
        return await self._apply_change(inp, note)

    async def _apply_change(self, inp: AgentSend, note: NoteFn) -> AgentResult:
        report = inp.workspace / "src" / "demo" / "factory_report.py"
        await self._log(note, "Writing src/demo/factory_report.py")
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(_report_module(order_in(inp), _answer_in(_task_of(inp))), encoding="utf-8")
        if self.rogue_files:
            return self._outside_view()
        await self._log(note, "Change ready.")
        summary = f"Added a generated report module for: {order_in(inp).strip()}"
        return hand_in(self.agent, inp, finished(summary))


# The fake planner's plan for any idea.
DEMO_PLAN = {
    "goal": "Reporting for the demo app",
    "outline": "1. Add the report module.\n2. Cover the report module with a test.",
    "tasks": [
        {
            "goal": "Add the report module",
            "context": "Add `src/demo/factory_report.py` with a `describe()` function.",
            "requirements": ["`describe()` returns a short human-readable summary."],
            "depends_on": [],
        },
        {
            "goal": "Cover the report module with a test",
            "context": "Add `tests/test_factory_report.py`.",
            "requirements": ["The test asserts that `describe()` mentions OpenFactory."],
            "depends_on": ["Add the report module"],
        },
    ],
}


class FakePlannerAgent(_FakeRole):
    """Deterministic planner for the test factory.

    One interview question while no answer has arrived, then a plan. It never touches files — the plan workflow's job is to
    file the issues, not to code.
    """

    def __init__(
        self, settings: Settings, *, ask: bool = True, agent: AgentRole = AgentRole.PLANNER
    ) -> None:
        super().__init__(settings, agent)
        self.ask = ask

    async def send(self, *, request: AgentSend, note: NoteFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self._record(inp)
        await self._log(note, "Reading the repository and the idea…")

        answer, verdict = answer_in(inp), inp.result_from(AgentRole.PLAN_REVIEWER)
        if self.ask and not answer and not verdict:
            await self._log(note, "One thing is unclear before I can plan this.")
            return hand_in(
                self.agent,
                inp,
                question_to_human("Which repository area should the issues target first?"),
            )

        if answer:
            await self._log(note, f"Using your answer: {answer}")

        await self._log(note, "Drafting the plan…")
        return hand_in(self.agent, inp, ("send_plan", DEMO_PLAN))


class FakePlanReviewerAgent(_FakeRole):
    """Deterministic plan reviewer for the test factory.

    Approves by default; `script` sets what it hands in, one call per send.
    """

    def __init__(self, settings: Settings, *, script: list[Call] | None = None) -> None:
        super().__init__(settings, AgentRole.PLAN_REVIEWER)
        self.script = list(script or [])
        self.sent_plans: list[Plan] = []

    async def send(self, *, request: AgentSend, note: NoteFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self._record(inp)
        self.sent_plans += [item for item in inp.received.values() if isinstance(item, Plan)]
        await note("message", "Judging the plan's readiness…")
        await asyncio.sleep(PACE)
        return hand_in(self.agent, inp, self.script.pop(0) if self.script else approval())


# The task the fake orchestrator sends by default: the demo app's report
# module and its falsifying test, matching what the fake implementer and the
# fake tester write and the fixture repository's layout.
DEFAULT_FAKE_GOAL = "Write the falsifying tests for the requested report module."


def _conflict_role(conflicts: list[str], round_number: int) -> str:
    """The delegate the fake orchestrator picks for these conflicts.

    Test-path conflicts go to the tester, source conflicts to the implementer,
    and mixed conflicts go to both in sequence: the tester resolves the test
    side first, then the implementer resolves what remains.
    """
    test_paths = [p for p in conflicts if p.startswith("tests/")]
    source_paths = [p for p in conflicts if p not in test_paths]
    if source_paths and not test_paths:
        return AgentRole.IMPLEMENTER
    if test_paths and not source_paths:
        return AgentRole.TESTER
    return AgentRole.TESTER if round_number % 2 == 1 else AgentRole.IMPLEMENTER


def _gate_output(settings: Settings, request: AgentSend) -> dict[str, str]:
    """What the orchestrator finds in the files of its failed gate, by command."""
    gate, steps = request.newest_result, StepFolders(settings.db_path.parent / "runs")
    if gate is None or gate.from_ != "factory" or conflict_in(request) is not None:
        return {}
    (file,) = (file for file, message in request.received.items() if message is gate)
    return {
        command.name: steps.text(request.run_id, beside(file, command.output_file))
        if command.output_file
        else ""
        for command in gate.commands
        if not command.succeeded
    }


def _quality_tasks(gate: Result | None) -> list[Call]:
    """One task per role with findings: the tester first."""
    found: dict[str, list[str]] = {}
    for item in gate.problems if gate else ():
        if item.kind == "quality":
            role = AgentRole.TESTER if item.file.startswith("tests/") else AgentRole.IMPLEMENTER
            found.setdefault(role, []).append(item.id)
    return [
        task_for(role, "Fix every problem of the quality gate.", problems=found[role])
        for role in (AgentRole.TESTER, AgentRole.IMPLEMENTER)
        if role in found
    ]


def _view_of(role: str) -> str:
    return "the declared test paths" if role == AgentRole.TESTER else "the source view"


def _verdict_task(verdict: Result) -> Call:
    """The rejected change goes to the tester first, when it has to act."""
    remarks = [item for item in verdict.problems if isinstance(item, RemarkProblem)]
    tester = any(remark.for_ == AgentRole.TESTER for remark in remarks)
    role = AgentRole.TESTER if tester else AgentRole.IMPLEMENTER
    return task_for(
        role,
        "Address the implementation reviewer's rejection in your view "
        f"({_view_of(role)}), preserving the original task.",
    )


def _relay(inp: AgentSend) -> Call:
    """The default chain: tests, then the implementation, then the commit."""
    for role in inp.to_pass_on:
        return task_for(role, "Do what the human says.", answer_in(inp) or "")
    if inp.message_from(AgentRole.TESTER):
        # TDD follow-through: the tester's round just changed the test suite,
        # so the implementation follows before anything is committed. (The
        # task words it without the declared literal — an implementer's task
        # may never name it.)
        return task_for(
            AgentRole.IMPLEMENTER,
            "The tester's round changed the suite that judges this "
            "change: implement or adjust the change inside the "
            "source view so it meets the new expectations; edit "
            "only files inside your view.",
        )
    if not (inp.workspace / "tests" / "test_factory_report.py").exists():
        # TDD: the tester writes the falsifying tests before any code.
        return task_for(AgentRole.TESTER, DEFAULT_FAKE_GOAL)
    if not (inp.workspace / "src" / "demo" / "factory_report.py").exists():
        return task_for(
            AgentRole.IMPLEMENTER,
            "Implement the requested report module inside the source "
            "view according to the declared acceptance behavior; "
            "edit only files inside your view.",
        )
    return commit_call(order_in(inp))


def commit_call(task: str) -> Call:
    """Both delegates have delivered their work: the relay is complete."""
    task_line = task.strip().splitlines()[0][:64] or "the requested change"
    return "send_commit", {
        "message": f"Add the report module for: {task_line}",
        "version": "minor",
        "title": f"Add the report module: {task_line}"[:256],
        "description": (
            "Implements the requested report module with its "
            "falsifying tests, as the relay prepared it."
        ),
    }


@dataclass
class _OrchestratorScript:
    """The keyword options that steer a `FakeOrchestratorAgent`."""

    ask: bool = False
    call: Call | None = None
    role: str | None = None
    conflict_roles: list[str] | None = None
    agent: AgentRole = AgentRole.ORCHESTRATOR


class FakeOrchestratorAgent(_FakeRole):
    """Deterministic orchestrator for the test factory.

    Optionally one question while no answer has arrived, then a task for the
    tester or the implementer, or the commit. It never writes a file. It passes a
    delegate's question on to the human, and the reply back in the asker's
    next task. Its default chain
    is TDD then completion: the tester writes the tests, the implementer
    codes, and once both artifacts exist the relay commits. A test can
    set the one `call` it makes every time, valid or not.
    """

    def __init__(self, settings: Settings, **options) -> None:
        script = _OrchestratorScript(**options)
        super().__init__(settings, script.agent)
        self.ask = script.ask
        self.call = script.call
        self.role = script.role
        self.conflict_roles = list(script.conflict_roles or [])
        self.sent_tasks: list[str] = []
        self.sent_views: list[list[str]] = []
        # What it read about each failed gate, by step; empty without one.
        self.sent_reports: list[dict[str, str]] = []
        self.sent_conflicts: list[list[str] | None] = []
        # The other agents' messages it was given.
        self.sent_verdicts: list[Result | None] = []
        self.sent_results: list[Result | None] = []
        # What the factory found, such as a broken rule.
        self.sent_findings: list[Result | None] = []
        self.sent_questions: list[Question | None] = []
        self.decisions: list[Task | Commit] = []
        self.conflict_rounds = 0
        self.asked = False
        self.pending_quality: list[Call] = []

    def _record(self, inp: AgentSend) -> None:
        super()._record(inp)
        self.sent_tasks.append(order_in(inp))
        self.sent_views.append(_seen(inp.workspace, self.agent))
        self.sent_reports.append(_gate_output(self.settings, inp))
        self.sent_conflicts.append(conflict_in(inp))
        self.sent_verdicts.append(inp.result_from(AgentRole.IMPLEMENTATION_REVIEWER))
        self.sent_findings.append(inp.result_from("factory"))
        results = [
            item
            for item in inp.received.values()
            if isinstance(item, Result) and item.from_ in DELEGATES
        ]
        self.sent_results.append(results[0] if results else None)
        self.sent_questions.append(inp.open_question)

    async def send(self, *, request: AgentSend, note: NoteFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self._record(inp)
        await self._log(note, "Reading the repository and the round's input…")

        answer = answer_in(inp)
        if self.ask and not self.asked and not answer:
            self.asked = True
            await self._log(note, "One thing is unclear before I can delegate.")
            return hand_in(
                self.agent,
                inp,
                question_to_human("Which agent should resolve the rebase conflict?"),
            )

        if answer:
            await self._log(note, f"Using your answer: {answer}")

        if self.call is not None:
            return hand_in(self.agent, inp, self.call)

        if inp.open_question and not answer:
            await self._log(note, "The repository does not settle the question.")
            asked = "\n".join(inp.open_question.text)
            return hand_in(self.agent, inp, question_to_human(asked))

        message = hand_in(self.agent, inp, self._decide(inp, self.sent_reports[-1]))
        assert isinstance(message, Task | Commit), message
        self.decisions.append(message)
        await self._log(note, f"Sending a {message.type}.")
        return message

    def _decide(self, inp: AgentSend, gate_output: dict[str, str]) -> Call:
        if inp.open_question:
            return task_for(
                inp.open_question.from_, "Go on with the answer.", f"{_ANSWER_MARK}{answer_in(inp)}"
            )
        conflicts = conflict_in(inp)
        if conflicts is not None:
            return self._conflict_task(conflicts)
        if tasks := _quality_tasks(inp.newest_result):
            # One task per role: the tester first, then the implementer.
            first, *self.pending_quality = tasks
            return first
        if self.pending_quality and self.sent_results[-1] is not None:
            return self.pending_quality.pop(0)
        if self.role:
            return task_for(self.role, f"Do this round's work in {_view_of(self.role)} only.")
        if gate_output:
            return task_for(
                AgentRole.IMPLEMENTER,
                "Fix the reported failing checks in the source view without "
                "breaking the task; leave declared test paths alone.",
            )
        if verdict := self.sent_verdicts[-1]:
            return _verdict_task(verdict)
        return _relay(inp)

    def _conflict_task(self, conflicts: list[str]) -> Call:
        """A stopped rebase: delegate the resolution, never commit — the graph
        rejects a commit while a conflict is unresolved, and the
        delegate's resolution round continues the rebase."""
        self.conflict_rounds += 1
        if self.conflict_roles:
            index = min(self.conflict_rounds - 1, len(self.conflict_roles) - 1)
            role = self.conflict_roles[index]
        else:
            role = self.role or _conflict_role(conflicts, self.conflict_rounds)
        return task_for(
            role,
            "Resolve every reported rebase conflict in your view, "
            f"editing {_view_of(role)} and preserving both sides; do not run "
            "Git or checks.",
        )


_FALSIFYING_TEST = textwrap.dedent(
    '''\
    """The falsifying test the deterministic tester writes.

    Written from the orchestrator's task alone — no implementation
    exists yet — it fails against any describe() that does not
    mention OpenFactory.
    """

    from demo.factory_report import describe


    def test_describe_mentions_openfactory() -> None:
        """The behavior the task calls out: describe() mentions OpenFactory."""
        assert "OpenFactory" in describe()
    '''
)


class FakeTesterAgent(_FakeDelegate):
    """Deterministic tester for the test factory.

    Optionally one question until a
    task carries the answer, then the falsifying tests written from the
    orchestrator's task alone — before any implementation exists. The fake's
    one test asserts ``describe()`` mentions OpenFactory, which a buggy
    implementation of the task fails. It writes its tests for real and never
    reports changed files — the factory derives them from the workspace. A
    test can inject ``rogue_files`` to make it write paths outside the
    declared test globs, exercising the tester node's loud view guard
    against actual file changes.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ask: bool = False,
        rogue_files: list[str] | None = None,
        agent: AgentRole = AgentRole.TESTER,
    ) -> None:
        super().__init__(settings, agent, ask, rogue_files)
        self.saw_source: list[bool] = []

    async def send(self, *, request: AgentSend, note: NoteFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self._record(inp)
        await self._log(note, "Reading the declared test paths and the task…")
        _assert_delegate_barrier(inp)

        resolution = await _resolve_visible_conflicts(
            inp.workspace, tests=True, note=note
        )
        if resolution is not None:
            return hand_in(self.agent, inp, resolution)

        answer = _answer_in(_task_of(inp))
        if self.ask and not answer:
            await self._log(note, "One thing is unclear before I can write the tests.")
            text = "Should the tests import the module through its public package path?"
            return hand_in(self.agent, inp, question(text))

        if answer:
            await self._log(note, f"Using the answer: {answer}")
        return await self._write_tests(inp, note)

    async def _write_tests(self, inp: AgentSend, note: NoteFn) -> AgentResult:
        self.saw_source.append(
            (inp.workspace / "src" / "demo" / "factory_report.py").exists()
        )
        await self._log(note, "Writing the falsifying tests…")
        test = inp.workspace / "tests" / "test_factory_report.py"
        await self._log(note, "Writing tests/test_factory_report.py")
        test.parent.mkdir(parents=True, exist_ok=True)
        test.write_text(_FALSIFYING_TEST, encoding="utf-8")
        if self.rogue_files:
            return self._outside_view()
        await self._log(note, "Tests ready.")
        summary = "Wrote the tests that falsify a buggy report module"
        return hand_in(self.agent, inp, finished(summary))


def _answered(inp: AgentSend) -> list[tuple[str, str]]:
    """Each question the human answered in this run, with their answer."""
    messages = list(inp.received.values())
    return [
        ("\n".join(before.text), "\n".join(message.text))
        for before, message in zip(messages, messages[1:], strict=False)
        if isinstance(message, Answer) and isinstance(before, Question)
    ]


# The rejection a test uses when its content does not matter.
DEFAULT_REJECTION = rejection(
    {AgentRole.IMPLEMENTER: "Cover the report module's error behavior in the change."}
)


@dataclass
class _ReviewScript:
    """The keyword options that steer a `FakeImplementationReviewerAgent`."""

    ask: bool = False
    script: list[Call] | None = None
    agent: AgentRole = AgentRole.IMPLEMENTATION_REVIEWER


class FakeImplementationReviewerAgent(_FakeRole):
    """Deterministic implementation reviewer for the test factory.

    Optionally one question while no answer has arrived, then the binary
    verdict. It approves by default; a test sets what it hands in through
    `script` — one call per send — and approval takes over once
    the script runs out. It never touches a file: the verdict is its only
    output.
    """

    def __init__(self, settings: Settings, **options) -> None:
        steer = _ReviewScript(**options)
        super().__init__(settings, steer.agent)
        self.ask = steer.ask
        self.script = list(steer.script or [])
        self.sent_tasks: list[str] = []
        self.sent_messages: list[dict] = []
        self.sent_diffs: list[str | None] = []
        self.sent_human_answers: list[list[tuple[str, str]]] = []
        self.sent_views: list[list[str]] = []

    def _record(self, inp: AgentSend) -> None:
        super()._record(inp)
        self.sent_tasks.append(order_in(inp))
        self.sent_messages.append(inp.received)
        steps = StepFolders(self.settings.db_path.parent / "runs")
        self.sent_diffs.append(steps.text(inp.run_id, inp.diff) if inp.diff else None)
        self.sent_human_answers.append(_answered(inp))
        self.sent_views.append(_seen(inp.workspace, self.agent))

    async def send(self, *, request: AgentSend, note: NoteFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self._record(inp)
        await self._log(note, "Reading the change against the authoritative prompt…")

        assert not any(isinstance(message, Result) for message in inp.received.values())

        if self.ask and not answer_in(inp):
            await self._log(note, "One thing is unclear before I can judge the change.")
            text = "Should the verdict also weigh the fixture's own tests?"
            return hand_in(self.agent, inp, question_to_human(text))

        call = self.script.pop(0) if self.script else approval()
        await self._log(note, "Handing in the verdict.")
        return hand_in(self.agent, inp, call)
