"""Deterministic in-process agent for the test factory.

It needs no model, no network, and no Docker, but exercises the same graph,
interrupt, commit, diff, and rebase-conflict paths as the real OpenCode agent
— including the persistent-session protocol (``open`` / ``send`` /
``close`` / ``close_run``). Production code never imports it; constructing
it requires ``Settings.testing``.
"""

from __future__ import annotations

import asyncio
import textwrap
from pathlib import Path

from ..agents.base import (
    DRAFTER,
    IMPLEMENTER,
    PLANNER,
    REVIEWER,
    TESTER,
    AgentHandle,
    AgentResult,
    ConflictReport,
    EmitFn,
)
from ..config import Settings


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


class FakeAgent:
    def __init__(
        self, settings: Settings, *, ask: bool = True, agent: str = IMPLEMENTER
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeAgent belongs to the test factory; set Settings(testing=True) "
                "in tests instead of production configuration."
            )
        self.settings = settings
        self.ask = ask
        self.agent = agent
        # Observability for tests: what the graph actually sent.
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_reports: list[str | None] = []
        self.sent_answers: list[str | None] = []
        self.sent_plans: list[dict | None] = []
        self.sent_tasks: list[str] = []
        self.sent_contexts: list[str] = []
        self.sent_conflicts: list[ConflictReport | None] = []
        # The reviewer's rejection section addressed to the implementer,
        # when a rejection's relay reaches its round (None otherwise).
        self.sent_feedback: list[str | None] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(0.12)

    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        self.opened.append(run_id)
        handle = AgentHandle(
            instance_id=run_id, session_id=f"ses_fake_{run_id}", agent=self.agent
        )
        await self._log(emit, f"Fake session opened: {handle.session_id}")
        return handle

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        self.closed.append(handle.instance_id)
        if emit is not None:
            await self._log(emit, f"Fake session closed: {handle.session_id}")

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def _resolve_conflicts(
        self, report: ConflictReport, workspace: Path, emit: EmitFn
    ) -> AgentResult:
        """The deterministic conflict round: resolve the marked files in place.

        Every reported path that exists in the workspace is rewritten without
        its conflict markers, keeping both sides' content. The round is
        autonomous by contract: no question is asked, nothing but workspace
        files is touched, and the automation owns staging plus continuing the
        rebase afterwards.
        """
        base = report.base_branch or "the configured base branch"
        await self._log(emit, f"A rebase onto {base} stopped with conflicts.")
        resolved: list[str] = []
        for path in report.conflicts:
            target = workspace / path
            if not target.is_file():
                await self._log(emit, f"No workspace file for the reported conflict {path}")
                continue
            text = target.read_text(encoding="utf-8", errors="replace")
            merged = _resolve_conflict_markers(text)
            if merged != text:
                target.write_text(merged, encoding="utf-8")
                resolved.append(path)
                await self._log(emit, f"Resolved the conflict in {path}")
        await self._log(emit, "Conflicts resolved; the rebase can continue.")
        return AgentResult(
            status="done",
            text="Resolved the rebase conflicts.",
            summary=f"Resolved the rebase conflicts onto {base}",
            changed_files=resolved,
        )

    async def send(
        self,
        handle: AgentHandle,
        *,
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        implementation_plan: dict | None = None,
        review_feedback: str | None = None,
        diff: str | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        self.sent_reports.append(check_report)
        self.sent_answers.append(answer)
        self.sent_plans.append(implementation_plan)
        self.sent_tasks.append(task)
        self.sent_contexts.append(repo_context)
        self.sent_conflicts.append(conflict_report)
        self.sent_feedback.append(review_feedback)
        await self._log(emit, "Reading the repository and the task…")
        await self._log(emit, f"Repository context: {repo_context or 'empty'}")

        if conflict_report:
            # A conflict-resolution round: autonomous, through the same
            # session, and file edits only — like the real agent's prompt.
            return await self._resolve_conflicts(conflict_report, workspace, emit)

        if check_report:
            # A fix round: the report came back through the same session.
            await self._log(
                emit, f"Fixing the reported checks: {check_report.strip()[:120]}"
            )
            return AgentResult(
                status="done",
                text="Fixed the checks.",
                summary="Fixed the failing static checks",
            )

        if review_feedback is not None:
            # A rejection's relay round: the reviewer's verdict is already
            # in the session; the implementer redoes its deterministic
            # change, exactly like the real agent re-codes. A `none`
            # section means the change it must answer sits upstream.
            await self._log(
                emit,
                "The reviewer rejected the change; re-coding my round."
                if review_feedback.strip().lower() != "none"
                else "The reviewer rejected the change; the relay upstream "
                "changed, and I re-code my round against it.",
            )

        if self.ask and not answer:
            await self._log(emit, "I need one clarification before writing code.")
            return AgentResult(
                status="question",
                text="Question: Should I add a unit test for the new module?",
                question="Should I add a unit test for the new module?",
            )

        await self._log(emit, "Applying the change…")
        if answer:
            await self._log(emit, f"Using your answer: {answer}")

        report = workspace / "src" / "demo" / "factory_report.py"
        await self._log(emit, "Writing src/demo/factory_report.py")
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            textwrap.dedent(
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
            ),
            encoding="utf-8",
        )

        # The fake implementer writes only source, exactly like the real
        # one behind the information barrier: the tests are the tester's,
        # so even an answer that says "add a test" changes no test path.
        changed = ["src/demo/factory_report.py"]

        await self._log(emit, "Change ready.")
        return AgentResult(
            status="done",
            text="Implemented the requested change.",
            summary=f"Added a generated report module for: {task.strip()}",
            changed_files=changed,
        )


class FakePlannerAgent:
    """Deterministic planner for the test factory.

    Follows the planner's result protocol: one interview question while no
    answer has arrived, then a plan — a titled goal, a brief outline, and one
    item per step. It never touches files — the plan workflow's job is to
    file the issues, not to code.
    """

    def __init__(
        self, settings: Settings, *, ask: bool = True, agent: str = PLANNER
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakePlannerAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production configuration."
            )
        self.settings = settings
        self.ask = ask
        self.agent = agent
        # Observability for tests: what the graph actually sent.
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_answers: list[str | None] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(0.12)

    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        self.opened.append(run_id)
        handle = AgentHandle(
            instance_id=run_id, session_id=f"ses_fakeplanner_{run_id}", agent=self.agent
        )
        await self._log(emit, f"Fake planner session opened: {handle.session_id}")
        return handle

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        self.closed.append(handle.instance_id)
        if emit is not None:
            await self._log(emit, f"Fake planner session closed: {handle.session_id}")

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(
        self,
        handle: AgentHandle,
        *,
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        implementation_plan: dict | None = None,
        review_feedback: str | None = None,
        diff: str | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        # Rebase conflicts and rejection relays are other roles' inputs;
        # the planner accepts the contract arguments but the plan
        # workflow never sends them.
        self.sent_answers.append(answer)
        await self._log(emit, "Reading the repository and the idea…")
        await self._log(emit, f"Repository context: {repo_context or 'empty'}")

        if self.ask and not answer:
            await self._log(emit, "One thing is unclear before I can plan this.")
            return AgentResult(
                status="question",
                text="Question: Which repository area should the issues target first?",
                question="Which repository area should the issues target first?",
            )

        if answer:
            await self._log(emit, f"Using your answer: {answer}")

        await self._log(emit, "Drafting the plan…")
        return AgentResult(
            status="done",
            text=f"Planned the idea: {task.strip()}",
            goal_title="Reporting for the demo app",
            plan="1. Add the report module.\n2. Cover the report module with a test.",
            items=[
                {
                    "title": "Add the report module",
                    "contribution": (
                        "Add `src/demo/factory_report.py` with a `describe()` "
                        "function that returns a short human-readable summary."
                    ),
                },
                {
                    "title": "Cover the report module with a test",
                    "contribution": (
                        "Add `tests/test_factory_report.py` asserting that "
                        "`describe()` mentions OpenFactory."
                    ),
                },
            ],
        )


# The shaped plan the fake drafter returns by default: the demo app's
# report module, matching what the fake implementer writes and the fixture
# repository's layout.
DEFAULT_FAKE_PLAN = {
    "goal": "Add a report module to the demo app",
    "interfaces": [
        {
            "signature": "def describe() -> str",
            "contract": (
                "Returns a short human-readable summary of the change; "
                "no side effects, never raises."
            ),
            "location": "src/demo/factory_report.py",
        }
    ],
    "acceptance_criteria": [
        "describe() mentions OpenFactory",
        "the module has no import-time side effects",
    ],
    "steps": [
        "Add src/demo/factory_report.py with describe()",
        "Cover describe() with a test",
    ],
    "known_bugs": [],
}


class FakeDrafterAgent:
    """Deterministic drafter for the test factory.

    Follows the drafter's result protocol: optionally one question while no
    answer has arrived, then a shaped implementation plan — the goal, the
    interfaces, the acceptance criteria, the ordered steps, and the known
    bugs to cover with regression tests. It never writes a file: the plan is
    its only output, and a test can inject an unshaped `plan` to exercise
    the draft node's loud validation failure.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ask: bool = False,
        plan: dict | None = None,
        agent: str = DRAFTER,
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeDrafterAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production "
                "configuration."
            )
        self.settings = settings
        self.ask = ask
        self.plan = plan
        self.agent = agent
        # Observability for tests: what the graph actually sent.
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_tasks: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_contexts: list[str] = []
        # The reviewer's rejection section addressed to the drafter, when
        # a rejection's relay reaches its round (None otherwise).
        self.sent_feedback: list[str | None] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(0.12)

    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        self.opened.append(run_id)
        handle = AgentHandle(
            instance_id=run_id, session_id=f"ses_fakedrafter_{run_id}", agent=self.agent
        )
        await self._log(emit, f"Fake drafter session opened: {handle.session_id}")
        return handle

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        self.closed.append(handle.instance_id)
        if emit is not None:
            await self._log(emit, f"Fake drafter session closed: {handle.session_id}")

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(
        self,
        handle: AgentHandle,
        *,
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        implementation_plan: dict | None = None,
        review_feedback: str | None = None,
        diff: str | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        # Fix rounds, conflicts, and plans are other roles' inputs; the
        # drafter accepts the contract arguments but the draft node never
        # sends them. A rejection's relay round arrives as this role's
        # own feedback section.
        self.sent_tasks.append(task)
        self.sent_answers.append(answer)
        self.sent_contexts.append(repo_context)
        self.sent_feedback.append(review_feedback)
        await self._log(emit, "Reading the repository and the task…")
        await self._log(emit, f"Repository context: {repo_context or 'empty'}")

        if review_feedback is not None:
            # A rejection's relay round: the reviewer judged the plan, and
            # the drafter re-drafts it — its own section when one is
            # addressed to it, in the same session that drafted before.
            await self._log(
                emit,
                "The reviewer rejected the plan; re-drafting it against "
                f"the task: {review_feedback.strip()[:120]}",
            )

        if self.ask and not answer:
            await self._log(emit, "One thing is unclear before I can draft the plan.")
            return AgentResult(
                status="question",
                text="Question: Should the plan cover the report module's error behavior?",
                question="Should the plan cover the report module's error behavior?",
            )

        if answer:
            await self._log(emit, f"Using your answer: {answer}")

        if self.plan is not None:
            # A test-injected plan, shaped or not; the draft node decides.
            await self._log(emit, "Returning the injected plan.")
            return AgentResult(
                status="done",
                text=f"Drafted the plan: {task.strip()}",
                implementation_plan=self.plan,
            )

        await self._log(emit, "Drafting the plan…")
        return AgentResult(
            status="done",
            text=f"Drafted the plan for: {task.strip()}",
            summary="Drafted the implementation plan for the report module",
            implementation_plan=dict(DEFAULT_FAKE_PLAN),
        )


class FakeTesterAgent:
    """Deterministic tester for the test factory.

    Follows the tester's result protocol: optionally one question while
    no answer has arrived, then the falsifying tests written from the
    plan alone — before any implementation exists. The fake's one test is
    the plan's acceptance criterion turned against the code: a
    ``tests/test_factory_report.py`` asserting ``describe()`` mentions
    OpenFactory, which a buggy implementation of ``DEFAULT_FAKE_PLAN``
    fails. A test can inject ``changed_files`` to exercise the tester
    node's loud validation of paths outside the declared test globs.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ask: bool = False,
        changed_files: list[str] | None = None,
        agent: str = TESTER,
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeTesterAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production "
                "configuration."
            )
        self.settings = settings
        self.ask = ask
        self.changed_files = changed_files
        self.agent = agent
        # Observability for tests: what the graph actually sent.
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_tasks: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_plans: list[dict | None] = []
        self.sent_contexts: list[str] = []
        # The reviewer's rejection section addressed to the tester, when
        # a rejection's relay reaches its round (None otherwise).
        self.sent_feedback: list[str | None] = []
        # Whether any implementation existed when the tests were written:
        # the tester works from the plan alone, never from code.
        self.saw_source: list[bool] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(0.12)

    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        self.opened.append(run_id)
        handle = AgentHandle(
            instance_id=run_id, session_id=f"ses_faketester_{run_id}", agent=self.agent
        )
        await self._log(emit, f"Fake tester session opened: {handle.session_id}")
        return handle

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        self.closed.append(handle.instance_id)
        if emit is not None:
            await self._log(emit, f"Fake tester session closed: {handle.session_id}")

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(
        self,
        handle: AgentHandle,
        *,
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        implementation_plan: dict | None = None,
        review_feedback: str | None = None,
        diff: str | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        # Fix rounds and conflicts are the implementer's inputs; the
        # tester accepts the contract arguments but its node never sends
        # them. A rejection's relay round arrives as this role's own
        # feedback section — the explicit `none` when the drafter's
        # section is what re-selected the tester.
        self.sent_tasks.append(task)
        self.sent_answers.append(answer)
        self.sent_plans.append(implementation_plan)
        self.sent_contexts.append(repo_context)
        self.sent_feedback.append(review_feedback)
        await self._log(emit, "Reading the declared test paths and the plan…")
        await self._log(emit, f"Repository context: {repo_context or 'empty'}")

        if review_feedback is not None:
            await self._log(
                emit,
                "The reviewer rejected the change; rewriting the tests."
                if review_feedback.strip().lower() != "none"
                else "The reviewer rejected the change; the plan changed "
                "upstream, and I rewrite the tests against it.",
            )

        if self.ask and not answer:
            await self._log(emit, "One thing is unclear before I can write the tests.")
            return AgentResult(
                status="question",
                text="Question: Should the tests import the module through its public package path?",
                question="Should the tests import the module through its public package path?",
            )

        if answer:
            await self._log(emit, f"Using your answer: {answer}")

        # The tests are written from the plan alone: whatever the
        # implementer will write does not exist yet, and this records it.
        self.saw_source.append((workspace / "src" / "demo" / "factory_report.py").exists())
        await self._log(emit, "Writing the falsifying tests…")
        test = workspace / "tests" / "test_factory_report.py"
        await self._log(emit, "Writing tests/test_factory_report.py")
        test.parent.mkdir(parents=True, exist_ok=True)
        test.write_text(
            textwrap.dedent(
                '''\
                """The falsifying test the deterministic tester writes.

                Drafted from the plan alone — no implementation exists yet —
                it fails against any describe() that does not mention
                OpenFactory.
                """

                from demo.factory_report import describe


                def test_describe_mentions_openfactory() -> None:
                    """The plan's acceptance criterion: describe() mentions OpenFactory."""
                    assert "OpenFactory" in describe()
                '''
            ),
            encoding="utf-8",
        )

        # The reported listing is the contract the tester node validates;
        # a test can inject a rogue path to exercise the loud failure.
        changed = (
            list(self.changed_files)
            if self.changed_files is not None
            else ["tests/test_factory_report.py"]
        )
        await self._log(emit, "Tests ready.")
        return AgentResult(
            status="done",
            text="Wrote the falsifying tests.",
            summary="Wrote the tests that falsify a buggy report module",
            changed_files=changed,
        )


# The rejection a scripted round-trip returns when a test scripts a
# rejection without naming its feedback: the minimal valid shape, an
# instruction for the implementer alone.
DEFAULT_FAKE_FEEDBACK = {
    "drafter": "none",
    "tester": "none",
    "implementer": "Cover the report module's error behavior in the change.",
}


class FakeReviewerAgent:
    """Deterministic reviewer for the test factory.

    Follows the reviewer's result protocol: optionally one question
    while no answer has arrived, then the binary verdict. It approves by
    default; a test scripts verdicts through `script` — one step per
    send, each `{"approved": True}`, `{"approved": False, "feedback":
    {...}}`, or `{"question": "..."}` — and approval takes over once
    the script runs out, so a two-step reject-then-approve round-trip
    needs no loop bookkeeping. It never touches a file: the
    verdict is its only output, and the review node validates the whole
    rejection at once, so a test can inject an all-`none` or
    missing-section feedback to exercise the loud validation failure.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ask: bool = False,
        script: list[dict] | None = None,
        feedback: dict | None = None,
        agent: str = REVIEWER,
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeReviewerAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production "
                "configuration."
            )
        self.settings = settings
        self.ask = ask
        self.script = list(script or [])
        # The rejection shape a scripted rejection step uses when it names
        # no feedback of its own.
        self.feedback = feedback
        self.agent = agent
        # Observability for tests: what the graph actually sent.
        self.opened: list[str] = []
        self.closed: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_tasks: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_plans: list[dict | None] = []
        self.sent_diffs: list[str | None] = []
        self.sent_contexts: list[str] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(0.12)

    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        self.opened.append(run_id)
        handle = AgentHandle(
            instance_id=run_id, session_id=f"ses_fakereviewer_{run_id}", agent=self.agent
        )
        await self._log(emit, f"Fake reviewer session opened: {handle.session_id}")
        return handle

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        self.closed.append(handle.instance_id)
        if emit is not None:
            await self._log(emit, f"Fake reviewer session closed: {handle.session_id}")

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(
        self,
        handle: AgentHandle,
        *,
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        implementation_plan: dict | None = None,
        review_feedback: str | None = None,
        diff: str | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        # Reports, conflicts, and rejection sections are the relay
        # agents' inputs; the reviewer accepts the contract arguments but
        # its node never sends them.
        self.sent_tasks.append(task)
        self.sent_answers.append(answer)
        self.sent_plans.append(implementation_plan)
        self.sent_diffs.append(diff)
        self.sent_contexts.append(repo_context)
        await self._log(emit, "Reading the change against the authoritative prompt…")
        await self._log(emit, f"Repository context: {repo_context or 'empty'}")

        if self.ask and not answer:
            await self._log(emit, "One thing is unclear before I can judge the change.")
            return AgentResult(
                status="question",
                text="Question: Should the verdict also weigh the fixture's own tests?",
                question="Should the verdict also weigh the fixture's own tests?",
            )

        step = self.script.pop(0) if self.script else {"approved": True}
        if step.get("question"):
            question = str(step["question"])
            await self._log(emit, f"Question: {question}")
            return AgentResult(
                status="question",
                text=f"Question: {question}",
                question=question,
            )
        if not step.get("approved", True):
            feedback = step.get("feedback") or self.feedback or DEFAULT_FAKE_FEEDBACK
            await self._log(emit, "Rejecting the change with structured feedback.")
            return AgentResult(
                status="done",
                text="Rejected the change.",
                summary="Rejected the change with reviewer feedback",
                approved=False,
                feedback=dict(feedback),
            )
        await self._log(emit, "Approving the change.")
        return AgentResult(
            status="done",
            text="Approved the change.",
            summary="Approved the change as production-ready",
            approved=True,
        )
