"""Deterministic in-process agents for the test factory.

They need no model, no network, and no Docker, but exercise the same graph,
interrupt, commit, diff, and rebase-conflict paths as the real agents,
including their protocol (``send`` / ``close_run``). Production code never imports them; constructing
them requires ``Settings.testing``.
"""

from __future__ import annotations

import asyncio
import textwrap
from pathlib import Path

from ..agents.base import (
    AgentDone,
    AgentQuestion,
    AgentResult,
    AgentResultDone,
    AgentRole,
    AgentSend,
    ConflictReport,
    DelegateResult,
    EmitFn,
    HumanAnswer,
)
from ..agents.dossier import QUALITY_SECTION, view_listing
from ..config import Settings
from ..models import (
    CommitDecision,
    DelegateDecision,
    ImplementationReviewFeedback,
    PlanItem,
    PlanProposal,
)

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
    workspace: Path, *, tests: bool, emit: EmitFn
) -> AgentResult | None:

    """Resolve marked files in this role's view, the way a delegate round does."""
    paths = _conflicted_files(workspace, tests=tests)
    if not paths:
        return None
    base = "the configured base branch"
    await emit("log", f"A rebase onto {base} stopped with conflicts.", {"stream": "agent"})
    resolved: list[str] = []
    for path in paths:
        target = workspace / path
        text = target.read_text(encoding="utf-8", errors="replace")
        merged = _resolve_conflict_markers(text)
        if merged != text:
            target.write_text(merged, encoding="utf-8")
            resolved.append(path)
            await emit("log", f"Resolved the conflict in {path}", {"stream": "agent"})
    await emit("log", "Conflicts resolved; the rebase can continue.", {"stream": "agent"})
    role = AgentRole.TESTER if tests else AgentRole.IMPLEMENTER
    return AgentDone(
        agent=role,
        text="Resolved the rebase conflicts.",
        payload=AgentResultDone(
            agent=role,
            summary=f"Resolved the rebase conflicts onto {base}",
            changed_files=resolved,
        ),
    )


class FakeAgent:
    """Deterministic implementer for the test factory.

    Writes its change for real — the graph derives the round's changed
    files from the workspace, never from the result payload — and never
    reports changed files. `rogue_files` makes it write paths outside its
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
        if not settings.testing:
            raise RuntimeError(
                "FakeAgent belongs to the test factory; set Settings(testing=True) "
                "in tests instead of production configuration."
            )
        self.settings = settings
        self.ask = ask
        self.rogue_files = list(rogue_files or [])
        self.agent = agent
        # Observability for tests: what the graph actually sent.
        self.sent_runs: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_reports: list[str | None] = []
        self.sent_answers: list[str | None] = []
        self.sent_corrections: list[str | None] = []
        self.sent_briefs: list[str | None] = []
        self.sent_tasks: list[str] = []
        self.sent_views: list[str] = []
        self.sent_conflicts: list[ConflictReport | None] = []
        self.sent_feedback: list[str | None] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(PACE)

    async def close_run(self, run_id: str) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self.sent_runs.append(inp.run_id)
        self.sent_reports.append(inp.check_report)
        self.sent_answers.append(inp.answer)
        self.sent_corrections.append(inp.correction)
        self.sent_briefs.append(inp.brief)
        self.sent_tasks.append(inp.task)
        self.sent_views.append(view_listing(inp.workspace, self.agent, inp.checks))
        self.sent_conflicts.append(inp.conflict_report)
        self.sent_feedback.append(inp.review_feedback)
        await self._log(emit, "Reading the repository and the brief…")

        # Raw gate reports, conflict reports, and implementation reviewer sections never
        # reach this session. A conflict round arrives as a brief asking to
        # resolve the marked files in this role's view.
        assert inp.check_report is None
        assert inp.conflict_report is None
        assert inp.review_feedback is None
        # Another delegate's result never crosses into this session.
        assert inp.delegate_result is None

        resolution = await _resolve_visible_conflicts(
            inp.workspace, tests=False, emit=emit
        )
        if resolution is not None:
            return resolution

        if self.ask and not inp.answer:
            await self._log(emit, "I need one clarification before writing code.")
            return AgentQuestion(
                agent=self.agent,
                question="Should I add a unit test for the new module?",
                text="Question: Should I add a unit test for the new module?",
            )

        await self._log(emit, "Applying the change…")
        if inp.answer:
            await self._log(emit, f"Using your answer: {inp.answer}")

        report = inp.workspace / "src" / "demo" / "factory_report.py"
        await self._log(emit, "Writing src/demo/factory_report.py")
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            textwrap.dedent(
                f'''\
                """Generated by OpenFactory.

                Task:
                    {inp.task.strip()}

                Clarification:
                    {inp.answer or "none"}

                This file is the deterministic test agent's output.
                """


                TASK = {inp.task.strip()!r}
                ANSWER = {inp.answer!r}


                def describe() -> str:
                    """Return a short human-readable summary of this change."""
                    return f"OpenFactory handled: {{TASK}}"
                '''
            ),
            encoding="utf-8",
        )
        for rogue in self.rogue_files:
            # A deliberate out-of-view write: the graph's guard must catch
            # the real file change, derived from the workspace diff.
            target = inp.workspace / rogue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("rogue\n", encoding="utf-8")
            await self._log(emit, f"Writing {rogue}")
        await self._log(emit, "Change ready.")
        summary = f"Added a generated report module for: {inp.task.strip()}"
        return AgentDone(
            agent=self.agent,
            text="Implemented the requested change.",
            # No changed_files: the factory derives them from the workspace.
            payload=AgentResultDone(agent=self.agent, summary=summary),
        )


class FakePlannerAgent:
    """Deterministic planner for the test factory.

    Follows the planner's result protocol: one interview question while no
    answer has arrived, then a plan — a titled goal, a brief outline, and one
    item per step. It never touches files — the plan workflow's job is to
    file the issues, not to code.
    """

    def __init__(
        self, settings: Settings, *, ask: bool = True, agent: AgentRole = AgentRole.PLANNER
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakePlannerAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production configuration."
            )
        self.settings = settings
        self.ask = ask
        self.agent = agent
        self.sent_runs: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_corrections: list[str | None] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(PACE)

    async def close_run(self, run_id: str) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self.sent_runs.append(inp.run_id)
        self.sent_answers.append(inp.answer)
        self.sent_corrections.append(inp.correction)
        await self._log(emit, "Reading the repository and the idea…")

        if self.ask and not inp.answer and not inp.review_feedback:
            await self._log(emit, "One thing is unclear before I can plan this.")
            return AgentQuestion(
                agent=self.agent,
                question="Which repository area should the issues target first?",
                text="Question: Which repository area should the issues target first?",
            )

        if inp.answer:
            await self._log(emit, f"Using your answer: {inp.answer}")

        await self._log(emit, "Drafting the plan…")
        summary = f"Planned the idea: {inp.task.strip()}"
        return AgentDone(
            agent=self.agent,
            text=summary,
            payload=AgentResultDone(
                agent=self.agent,
                summary=summary,
                proposal=PlanProposal(
                    goal_title="Reporting for the demo app",
                    plan="1. Add the report module.\n2. Cover the report module with a test.",
                    items=[
                        PlanItem(
                            title="Add the report module",
                            contribution=(
                                "Add `src/demo/factory_report.py` with a `describe()` "
                                "function.\n\nAcceptance criteria:\n"
                                "- `describe()` returns a short human-readable summary."
                            ),
                        ),
                        PlanItem(
                            title="Cover the report module with a test",
                            contribution=(
                                "Add `tests/test_factory_report.py`.\n\n"
                                "Acceptance criteria:\n"
                                "- The test asserts that `describe()` mentions OpenFactory.\n\n"
                                'Depends on "Add the report module"'
                            ),
                        ),
                    ],
                ),
            ),
        )


class FakePlanReviewerAgent:
    """Deterministic plan reviewer for the test factory.

    Approves by default; `script` sets verdicts, one step per send, each
    `{"approved": True}`, `{"approved": False, "feedback": {"planner": ...}}`,
    or `{"question": "..."}`. An unshaped rejection is returned as malformed
    wire data.
    """

    def __init__(self, settings: Settings, *, script: list[dict] | None = None) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakePlanReviewerAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production configuration."
            )
        self.settings = settings
        self.agent = AgentRole.PLAN_REVIEWER
        self.script = list(script or [])
        self.sent_runs: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_corrections: list[str | None] = []
        self.sent_proposals: list[PlanProposal | None] = []

    async def close_run(self, run_id: str) -> None:
        self.closed_runs.append(run_id)

    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self.sent_runs.append(inp.run_id)
        self.sent_answers.append(inp.answer)
        self.sent_corrections.append(inp.correction)
        self.sent_proposals.append(inp.proposal)
        await emit("log", "Judging the plan's readiness…", {"stream": "agent"})
        await asyncio.sleep(PACE)

        step = self.script.pop(0) if self.script else {"approved": True}
        if step.get("question"):
            question = str(step["question"])
            return AgentQuestion(agent=self.agent, question=question, text=question)
        approved = step.get("approved", True)
        summary = "Approved the plan" if approved else "Rejected the plan"
        data = {"summary": summary, "approved": approved}
        if not approved:
            data["feedback"] = step.get("feedback")
        try:
            payload = AgentResultDone(agent=self.agent, **data)
        except ValueError:
            return malformed_result(data, agent=self.agent, summary=summary)
        return AgentDone(agent=self.agent, text=summary, payload=payload)


# The brief the fake orchestrator relays by default: the demo app's report
# module and its falsifying test, matching what the fake implementer and the
# fake tester write and the fixture repository's layout.
DEFAULT_FAKE_BRIEF = "Write the falsifying tests for the requested report module."


def malformed_result(payload: dict, *, agent: AgentRole, summary: str = "") -> AgentDone:
    """Simulate a model that emitted an unshaped `OPENFACTORY_RESULT` line.

    The typed result normally refuses an unshaped done payload at
    construction. Tests of the graph's loud-validation paths bypass that
    constructor deliberately, so the node under test sees exactly the
    malformed wire data a real model could emit.
    """
    return AgentDone.model_construct(
        agent=agent,
        text=summary,
        payload={"agent": agent, **payload},
    )


def _conflict_role(report: ConflictReport, round_number: int) -> str:
    """The delegate the fake orchestrator picks for a conflict report.

    Test-path conflicts go to the tester, source conflicts to the implementer,
    and mixed conflicts go to both in sequence: the tester resolves the test
    side first, then the implementer resolves what remains.
    """
    test_paths = [p for p in report.conflicts if p.startswith("tests/")]
    source_paths = [p for p in report.conflicts if p not in test_paths]
    if source_paths and not test_paths:
        return AgentRole.IMPLEMENTER
    if test_paths and not source_paths:
        return AgentRole.TESTER
    return AgentRole.TESTER if round_number % 2 == 1 else AgentRole.IMPLEMENTER


def _quality_briefs(report: str) -> list[tuple[str, str]]:
    """One brief per role section of a quality report, in the report's order."""
    briefs = []
    for part in report.split(f"### {QUALITY_SECTION} ")[1:]:
        role, _, body = part.partition(" ")
        findings = body.partition("\n")[2].strip()
        brief = f"Fix every quality finding below.\n\n{findings}"
        limit = DelegateDecision.model_fields["brief"].metadata[0].max_length
        briefs.append((role, brief[:limit]))
    return briefs


class FakeOrchestratorAgent:
    """Deterministic orchestrator for the test factory.

    Follows the orchestrator's result protocol: optionally one question while
    no answer has arrived, then one validated routing decision — a delegate
    round for the tester or the implementer, or the commit decision with its
    structured commit instruction. It never writes a file. Its default chain
    is TDD then completion: the tester writes the tests, the implementer
    codes, and once both artifacts exist the relay commits. A test can
    inject an unshaped `delegate` to exercise the orchestrator node's loud
    validation failure, or a full `commit` decision to exercise the commit
    path.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ask: bool = False,
        delegate: dict | None = None,
        role: str | None = None,
        conflict_roles: list[str] | None = None,
        agent: AgentRole = AgentRole.ORCHESTRATOR,
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeOrchestratorAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production "
                "configuration."
            )
        self.settings = settings
        self.ask = ask
        self.delegate = delegate
        self.role = role
        self.conflict_roles = list(conflict_roles or [])
        self.agent = agent
        self.sent_runs: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_tasks: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_corrections: list[str | None] = []
        self.sent_views: list[str] = []
        self.sent_reports: list[str | None] = []
        self.sent_conflicts: list[ConflictReport | None] = []
        self.sent_feedback: list[str | None] = []
        self.sent_delegate_results: list[DelegateResult | None] = []
        self.decisions: list[dict] = []
        self.conflict_rounds = 0
        self.asked = False
        self.pending_quality: list[tuple[str, str]] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(PACE)

    async def close_run(self, run_id: str) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self.sent_runs.append(inp.run_id)
        self.sent_tasks.append(inp.task)
        self.sent_answers.append(inp.answer)
        self.sent_corrections.append(inp.correction)
        self.sent_views.append(view_listing(inp.workspace, self.agent, inp.checks))
        self.sent_reports.append(inp.check_report)
        self.sent_conflicts.append(inp.conflict_report)
        self.sent_feedback.append(inp.review_feedback)
        self.sent_delegate_results.append(inp.delegate_result)
        await self._log(emit, "Reading the repository and the round's input…")

        if self.ask and not self.asked and not inp.answer:
            self.asked = True
            await self._log(emit, "One thing is unclear before I can delegate.")
            return AgentQuestion(
                agent=self.agent,
                question="Which agent should resolve the rebase conflict?",
                text="Question: Which agent should resolve the rebase conflict?",
            )

        if inp.answer:
            await self._log(emit, f"Using your answer: {inp.answer}")

        if self.delegate is not None:
            await self._log(emit, "Returning the injected delegate decision.")
            try:
                decision = DelegateDecision.model_validate(self.delegate)
            except ValueError:
                return malformed_result(
                    self.delegate, agent=self.agent, summary="Delegated the round"
                )
            return AgentDone(
                agent=self.agent,
                text=f"Delegated to the {decision.role}.",
                payload=AgentResultDone(
                    agent=self.agent,
                    summary="Delegated the round",
                    delegate=decision,
                ),
            )

        if inp.conflict_report:
            # A stopped rebase: delegate the resolution, never commit — the
            # graph rejects a commit decision while a conflict is unresolved,
            # and the delegate's resolution round continues the rebase.
            self.conflict_rounds += 1
            if self.conflict_roles:
                role = self.conflict_roles[min(self.conflict_rounds - 1, len(self.conflict_roles) - 1)]
            else:
                role = self.role or _conflict_role(inp.conflict_report, self.conflict_rounds)
            target = "the declared test paths" if role == AgentRole.TESTER else "the source view"
            decision = DelegateDecision(
                role=role,
                brief=(
                    "Resolve every reported rebase conflict in your view, "
                    f"editing {target} and preserving both sides; do not run "
                    "Git or checks."
                ),
            )
        elif inp.check_report and inp.check_stage == "quality":
            # One brief per section: the tester first, then the implementer.
            briefs = _quality_briefs(inp.check_report)
            (role, brief), *self.pending_quality = briefs
            decision = DelegateDecision(role=role, brief=brief)
        elif self.pending_quality and inp.delegate_result is not None:
            role, brief = self.pending_quality.pop(0)
            decision = DelegateDecision(role=role, brief=brief)
        elif self.role:
            role = self.role
            target = "the declared test paths" if role == AgentRole.TESTER else "the source view"
            decision = DelegateDecision(
                role=role, brief=f"Do this round's work in {target} only."
            )
        elif inp.check_report:
            decision = DelegateDecision(
                role=AgentRole.IMPLEMENTER,
                brief=(
                    "Fix the reported failing checks in the source view without "
                    "breaking the task; leave declared test paths alone."
                ),
            )
        elif inp.review_feedback is not None:
            role = (
                AgentRole.TESTER
                if "tester:" in inp.review_feedback.lower()
                and not inp.review_feedback.lower().startswith("tester: none")
                else AgentRole.IMPLEMENTER
            )
            target = "the declared test paths" if role == AgentRole.TESTER else "the source view"
            decision = DelegateDecision(
                role=role,
                brief=(
                    "Address the implementation reviewer's rejection in your view "
                    f"({target}), preserving the original task."
                ),
            )
        elif inp.delegate_result is not None and inp.delegate_result.role == "tester":
            # TDD follow-through: the tester's round just changed the test
            # suite, so the implementation follows before anything is
            # committed. (The brief words it without the declared literal —
            # an implementer brief may never name it.)
            decision = DelegateDecision(
                role=AgentRole.IMPLEMENTER,
                brief=(
                    "The tester's round changed the suite that judges this "
                    "change: implement or adjust the change inside the "
                    "source view so it meets the new expectations; edit "
                    "only files inside your view."
                ),
            )
        elif not (inp.workspace / "tests" / "test_factory_report.py").exists():
            # TDD: the tester writes the falsifying tests before any code.
            decision = DelegateDecision(role=AgentRole.TESTER, brief=DEFAULT_FAKE_BRIEF)
        elif not (inp.workspace / "src" / "demo" / "factory_report.py").exists():
            decision = DelegateDecision(
                role=AgentRole.IMPLEMENTER,
                brief=(
                    "Implement the requested report module inside the source "
                    "view according to the declared acceptance behavior; "
                    "edit only files inside your view."
                ),
            )
        else:
            # Both delegates have delivered their work: the relay is
            # complete, so commit it with the structured commit instruction.
            task_line = inp.task.strip().splitlines()[0][:64] or "the requested change"
            decision = DelegateDecision(
                role="commit",
                commit=CommitDecision(
                    message=f"Add the report module for: {task_line}",
                    version="minor",
                    mr_title=f"Add the report module: {task_line}"[:256],
                    mr_description=(
                        "Implements the requested report module with its "
                        "falsifying tests, as the relay prepared it."
                    ),
                ),
            )
        self.decisions.append(decision.model_dump())
        await self._log(emit, f"Delegating to the {decision.role}.")
        summary = f"Delegated the round to the {decision.role}"
        return AgentDone(
            agent=self.agent,
            text=f"Delegated to the {decision.role}.",
            payload=AgentResultDone(agent=self.agent, summary=summary, delegate=decision),
        )


class FakeTesterAgent:
    """Deterministic tester for the test factory.

    Follows the tester's result protocol: optionally one question while
    no answer has arrived, then the falsifying tests written from the
    orchestrator's brief alone — before any implementation exists. The fake's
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
        if not settings.testing:
            raise RuntimeError(
                "FakeTesterAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production "
                "configuration."
            )
        self.settings = settings
        self.ask = ask
        self.rogue_files = list(rogue_files or [])
        self.agent = agent
        self.sent_runs: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_tasks: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_corrections: list[str | None] = []
        self.sent_briefs: list[str | None] = []
        self.sent_views: list[str] = []
        self.sent_conflicts: list[ConflictReport | None] = []
        self.sent_feedback: list[str | None] = []
        self.saw_source: list[bool] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(PACE)

    async def close_run(self, run_id: str) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self.sent_runs.append(inp.run_id)
        self.sent_tasks.append(inp.task)
        self.sent_answers.append(inp.answer)
        self.sent_corrections.append(inp.correction)
        self.sent_briefs.append(inp.brief)
        self.sent_views.append(view_listing(inp.workspace, self.agent, inp.checks))
        self.sent_conflicts.append(inp.conflict_report)
        self.sent_feedback.append(inp.review_feedback)
        await self._log(emit, "Reading the declared test paths and the brief…")

        assert inp.check_report is None
        assert inp.conflict_report is None
        assert inp.review_feedback is None
        # Another delegate's result never crosses into this session.
        assert inp.delegate_result is None

        resolution = await _resolve_visible_conflicts(
            inp.workspace, tests=True, emit=emit
        )
        if resolution is not None:
            return resolution

        if self.ask and not inp.answer:
            await self._log(emit, "One thing is unclear before I can write the tests.")
            return AgentQuestion(
                agent=self.agent,
                question="Should the tests import the module through its public package path?",
                text="Question: Should the tests import the module through its public package path?",
            )

        if inp.answer:
            await self._log(emit, f"Using your answer: {inp.answer}")

        self.saw_source.append(
            (inp.workspace / "src" / "demo" / "factory_report.py").exists()
        )
        await self._log(emit, "Writing the falsifying tests…")
        test = inp.workspace / "tests" / "test_factory_report.py"
        await self._log(emit, "Writing tests/test_factory_report.py")
        test.parent.mkdir(parents=True, exist_ok=True)
        test.write_text(
            textwrap.dedent(
                '''\
                """The falsifying test the deterministic tester writes.

                Written from the orchestrator's brief alone — no implementation
                exists yet — it fails against any describe() that does not
                mention OpenFactory.
                """

                from demo.factory_report import describe


                def test_describe_mentions_openfactory() -> None:
                    """The behavior the brief calls out: describe() mentions OpenFactory."""
                    assert "OpenFactory" in describe()
                '''
            ),
            encoding="utf-8",
        )
        for rogue in self.rogue_files:
            # A deliberate out-of-glob write: the graph's guard must catch
            # the real file change, derived from the workspace diff.
            target = inp.workspace / rogue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("rogue\n", encoding="utf-8")
            await self._log(emit, f"Writing {rogue}")
        await self._log(emit, "Tests ready.")
        summary = "Wrote the tests that falsify a buggy report module"
        return AgentDone(
            agent=self.agent,
            text="Wrote the falsifying tests.",
            # No changed_files: the factory derives them from the workspace.
            payload=AgentResultDone(agent=self.agent, summary=summary),
        )


# The rejection a scripted round-trip returns when a test scripts a
# rejection without naming its feedback: the minimal valid shape, an
# instruction for the implementer alone.
DEFAULT_FAKE_FEEDBACK = {
    "tester": "none",
    "implementer": "Cover the report module's error behavior in the change.",
}


class FakeImplementationReviewerAgent:
    """Deterministic implementation reviewer for the test factory.

    Follows the implementation reviewer's result protocol: optionally one question
    while no answer has arrived, then the binary verdict. It approves by
    default; a test scripts verdicts through `script` — one step per
    send, each `{"approved": True}`, `{"approved": False, "feedback":
    {...}}`, or `{"question": "..."}` — and approval takes over once
    the script runs out. It never touches a file: the verdict is its only
    output, and the review node validates the whole rejection at once.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        ask: bool = False,
        script: list[dict] | None = None,
        feedback: dict | None = None,
        agent: AgentRole = AgentRole.IMPLEMENTATION_REVIEWER,
    ) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeImplementationReviewerAgent belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production "
                "configuration."
            )
        self.settings = settings
        self.ask = ask
        self.script = list(script or [])
        self.feedback = feedback
        self.agent = agent
        self.sent_runs: list[str] = []
        self.closed_runs: list[str] = []
        self.sent_tasks: list[str] = []
        self.sent_answers: list[str | None] = []
        self.sent_corrections: list[str | None] = []
        self.sent_briefs: list[str | None] = []
        self.sent_diffs: list[str | None] = []
        self.sent_human_answers: list[list[HumanAnswer]] = []
        self.sent_views: list[str] = []

    async def _log(self, emit: EmitFn, message: str, **data) -> None:
        await emit("log", message, {"stream": "agent", **data})
        await asyncio.sleep(PACE)

    async def close_run(self, run_id: str) -> None:
        """Close every agent session of the run; the fake records the sweep."""
        self.closed_runs.append(run_id)

    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult:
        inp = request.for_role(self.agent)
        self.sent_runs.append(inp.run_id)
        self.sent_tasks.append(inp.task)
        self.sent_answers.append(inp.answer)
        self.sent_corrections.append(inp.correction)
        self.sent_briefs.append(inp.brief)
        self.sent_diffs.append(inp.diff)
        self.sent_human_answers.append(inp.human_answers)
        self.sent_views.append(view_listing(inp.workspace, self.agent, inp.checks))
        await self._log(emit, "Reading the change against the authoritative prompt…")

        assert inp.check_report is None
        assert inp.conflict_report is None
        assert inp.review_feedback is None
        assert inp.brief is None

        if self.ask and not inp.answer:
            await self._log(emit, "One thing is unclear before I can judge the change.")
            return AgentQuestion(
                agent=self.agent,
                question="Should the verdict also weigh the fixture's own tests?",
                text="Question: Should the verdict also weigh the fixture's own tests?",
            )

        step = self.script.pop(0) if self.script else {"approved": True}
        if step.get("question"):
            question = str(step["question"])
            await self._log(emit, f"Question: {question}")
            return AgentQuestion(
                agent=self.agent,
                question=question,
                text=f"Question: {question}",
            )
        if not step.get("approved", True):
            feedback = step.get("feedback") or self.feedback or DEFAULT_FAKE_FEEDBACK
            try:
                sections = ImplementationReviewFeedback.model_validate(feedback)
            except ValueError:
                # Simulate a malformed wire rejection so the review node's
                # loud validation can be tested end to end.
                return malformed_result(
                    {"approved": False, "feedback": feedback},
                    agent=self.agent,
                    summary="Rejected the change with implementation reviewer feedback",
                )
            await self._log(emit, "Rejecting the change with structured feedback.")
            summary = "Rejected the change with implementation reviewer feedback"
            return AgentDone(
                agent=self.agent,
                text="Rejected the change.",
                payload=AgentResultDone(
                    agent=self.agent, summary=summary, approved=False, feedback=sections
                ),
            )
        await self._log(emit, "Approving the change.")
        summary = "Approved the change as production-ready"
        return AgentDone(
            agent=self.agent,
            text="Approved the change.",
            payload=AgentResultDone(agent=self.agent, summary=summary, approved=True),
        )
