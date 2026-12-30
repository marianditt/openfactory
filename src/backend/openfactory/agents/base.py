"""Agent runner interface, session handles, and result protocol.

An agent runner is role-specific. It keeps one conversation per (run, agent),
so no agent ever continues another's:

- ``send`` continues that conversation with one typed `AgentSend` — the
  initial task, a clarification answer, a failing check report, or a
  rebase-conflict report — each time in a fresh sandbox container.
- ``close_run`` deletes every conversation of a run.

An agent's result is one discriminated union: `AgentQuestion`, `AgentDone`,
or `AgentFailure`. The discriminator is the closed `status` set, so a result
that is neither a question, a done payload, nor a failure cannot exist — and
a `done` result always carries its role's typed payload, validated by the
same Pydantic models the graph enforces.

The deterministic test agents live in ``openfactory.testing`` and implement
the same protocol without Docker.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field

from ..config import Settings
from ..models import (
    CheckSpec,
    DelegateDecision,
    ImplementationReviewFeedback,
    PlanProposal,
    PlanReviewFeedback,
)

EmitFn = Callable[..., Awaitable[None]]


class AgentRole(StrEnum):
    """The agents the factory runs, one per workflow role.

    The name is the key for the agent's model list (`agent_models` in the
    database), for the built-in skill its view carries and the cockpit
    displays read-only, for the run's per-(run, agent) session, and — since
    every agent node in the graph is named for the role that runs it — for
    the phase the run's event stream carries.
    """

    IMPLEMENTER = "implementer"
    PLANNER = "planner"
    ORCHESTRATOR = "orchestrator"
    TESTER = "tester"
    IMPLEMENTATION_REVIEWER = "implementation_reviewer"
    PLAN_REVIEWER = "plan_reviewer"

    @property
    def label(self) -> str:
        """The role as people read it, for every text a user or an agent sees."""
        return self.value.replace("_", " ")


class Blocked(BaseModel):
    """A paused round: no connected account can run it at the moment."""

    # When the first model is available again, if only an allowance is missing.
    retry_at: datetime | None = None
    # The workspace before the round, as path to content hash.
    baseline: dict[str, str] = Field(default_factory=dict)


class ConflictReport(BaseModel):
    """A rebase onto the latest base that stopped with conflicts.

    The stopped rebase is left in place, so the workspace files already carry
    both sides of every conflict; this report is everything the orchestrator
    needs to delegate the resolution: the base the run was moving onto
    (``base_branch`` / ``base_sha``), where the run branch still sits
    (``head_sha``), the conflicted paths, and the mover's own message. The
    delegate resolves by editing files alone — the automation owns staging
    and continuing the rebase once the session replies.
    """

    base_branch: str | None = None
    base_sha: str | None = None
    head_sha: str | None = None
    conflicts: list[str] = Field(default_factory=list)
    output: str = ""


class DelegateResult(BaseModel):
    """What one completed delegate round reports back to the orchestrator.

    Both delegates — the tester and the implementer — always route back to
    the orchestrator, and this is the whole record of their round that
    crosses: which role ran, the summary the agent authored (the context
    the orchestrator and any follow-up round need), and the paths the
    factory derived from the workspace's before/after diff — the agent
    never reports changed files; the diff is the authority. The
    orchestrator needs exactly this much to decide the next step — another
    delegate round, or committing the work — and nothing else from the
    delegate's session ever crosses roles.
    """

    role: Literal["tester", "implementer"]
    summary: str = Field(min_length=1, max_length=20_000)
    changed_files: list[str] = Field(default_factory=list)


class DelegateQuestion(BaseModel):
    """What a delegate asked instead of finishing its round.

    The orchestrator answers it with the asker's next brief. Until then the
    question stays open, whatever else happens in the run.
    """

    role: Literal["tester", "implementer"]
    question: str = Field(min_length=1, max_length=20_000)
    changed_files: list[str] = Field(default_factory=list)


class HumanAnswer(BaseModel):
    """What the human told one agent of the run, and what they were asked."""

    asker: str
    question: str
    answer: str


class AgentSend(BaseModel):
    """The typed input to one agent send.

    The graph constructs one of these per round. Every field is validated at
    the boundary, and the information barrier is structural: `brief` is the
    only round-specific payload a delegate sees, while raw check reports,
    implementation reviewer feedback, conflict reports, and the previous delegate's result
    go to the orchestrator alone.
    """

    task: str
    answer: str | None = None
    # The failed gate round to act on; its report stays in files (`gate_reports`).
    check_report: str | None = None
    conflict_report: ConflictReport | None = None
    brief: str | None = None
    review_feedback: str | None = None
    # The previous delegate round's report-back — the only trace of that
    # round the orchestrator receives, and one no other role may see.
    delegate_result: DelegateResult | None = None
    # Orchestrator: the delegate's question it still has to answer.
    open_question: DelegateQuestion | None = None
    diff: str | None = None
    # Implementation reviewer: everything the human answered in this run, oldest first,
    # whichever agent asked. Their decisions can change what the prompt asks.
    human_answers: list[HumanAnswer] = Field(default_factory=list)
    # Plan reviewer: the proposal to judge, and what the human said so far.
    proposal: PlanProposal | None = None
    interview: list[str] = Field(default_factory=list)
    # The commands that judge the change. The implementer never learns them:
    # it works to the brief, not to its measurement.
    checks: list[CheckSpec] = Field(default_factory=list)
    # A factory-generated protocol correction for the role whose previous
    # result line failed its contract (ADR 0032). It rides the inbox like
    # the human's answer does, but it is never from the human: the graph
    # sets it immediately before the target role's own correction send,
    # so no other role's runner ever receives it.
    correction: str | None = None
    # What an earlier, interrupted attempt at this same round already changed.
    unfinished: list[str] = Field(default_factory=list)
    workspace: Path
    run_id: str = ""

    def for_role(self, role: AgentRole) -> AgentSend:
        """The view of this input allowed to cross into `role`'s session."""
        if role == AgentRole.ORCHESTRATOR:
            return self
        if role in (AgentRole.IMPLEMENTATION_REVIEWER, AgentRole.PLAN_REVIEWER):
            update: dict = {
                "check_report": None,
                "conflict_report": None,
                "brief": None,
                "review_feedback": None,
                "delegate_result": None,
                "open_question": None,
            }
            if role == AgentRole.IMPLEMENTATION_REVIEWER:
                update |= {"proposal": None, "interview": []}
            else:
                update["human_answers"] = []
            return self.model_copy(update=update)
        # Delegates (tester, implementer) receive only the relayed brief: never
        # raw reports, another delegate's result, or the human's own words. The
        # tester also learns how its tests are run. The planner receives the
        # human's answer and the plan reviewer's feedback.
        return self.model_copy(
            update={
                "answer": self.answer if role == AgentRole.PLANNER else None,
                "checks": self.checks if role == AgentRole.TESTER else [],
                "check_report": None,
                "conflict_report": None,
                "review_feedback": (
                    self.review_feedback if role == AgentRole.PLANNER else None
                ),
                "delegate_result": None,
                "open_question": None,
                "diff": None,
                "proposal": None,
                "interview": [],
                "human_answers": [],
            }
        )


class AgentResultDone(BaseModel):
    """The typed payload of a `done` agent result, discriminated by `agent`.

    An agent's result is one contract: the status plus exactly the payload
    its role is allowed to produce. The graph validates the whole payload
    (`DelegateDecision`, `ImplementationReviewFeedback`, `PlanProposal`, or changed paths)
    before any of it reaches state or another agent.
    """

    agent: AgentRole
    summary: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    # Orchestrator: a validated `DelegateDecision` (role + brief).
    delegate: DelegateDecision | None = None
    # Implementation reviewer and plan reviewer: a binary verdict and, on rejection, the
    # role's shaped feedback.
    approved: bool | None = None
    feedback: ImplementationReviewFeedback | PlanReviewFeedback | None = None
    # Planner: a validated `PlanProposal` (goal_title, plan, items).
    proposal: PlanProposal | None = None

    def completed(self) -> bool:
        """The role's done payload is complete and internally consistent."""
        if self.agent == AgentRole.ORCHESTRATOR:
            return self.delegate is not None
        if self.agent in (AgentRole.IMPLEMENTATION_REVIEWER, AgentRole.PLAN_REVIEWER):
            if self.approved is None:
                return False
            shape = (
                ImplementationReviewFeedback
                if self.agent == AgentRole.IMPLEMENTATION_REVIEWER
                else PlanReviewFeedback
            )
            return self.approved or isinstance(self.feedback, shape)
        if self.agent == AgentRole.PLANNER:
            return self.proposal is not None
        return True


class AgentQuestion(BaseModel):
    """One agent round that ends asking exactly one question.

    The question is the round's whole payload. A delegate asks the
    orchestrator, which answers with its next brief. Every other role asks the
    human, whose answer returns to that role's own session.
    """

    status: Literal["question"] = "question"
    agent: AgentRole
    question: str = Field(min_length=1, max_length=20_000)
    text: str = ""


class AgentDone(BaseModel):
    """One agent round that finished — its role's typed payload is mandatory."""

    status: Literal["done"] = "done"
    agent: AgentRole
    payload: AgentResultDone
    text: str = ""


class AgentFailure(BaseModel):
    """One round without an answer: it failed, or no account can run it now."""

    status: Literal["error", "blocked"] = "error"
    agent: AgentRole
    error: str = Field(min_length=1, max_length=20_000)
    # When a blocked round can go on, if that only takes time.
    retry_at: datetime | None = None
    text: str = ""


# One agent result, discriminated by its closed status set. Constructing a
# result that is none of these three shapes is a type error, not a runtime
# surprise the graph has to police.
AgentResult = Annotated[
    AgentQuestion | AgentDone | AgentFailure, Field(discriminator="status")
]


class AgentRunner(Protocol):
    async def send(self, *, request: AgentSend, emit: EmitFn) -> AgentResult: ...

    async def close_run(self, run_id: str) -> None: ...


def get_agent_runner(
    settings: Settings, store=None, *, agent: AgentRole = AgentRole.IMPLEMENTER
) -> AgentRunner:
    """The runner for one factory agent role.

    Production always returns the sandboxed runner; the deterministic test
    agents live in ``openfactory.testing`` and are only reachable when a test
    explicitly enables the test factory.
    """
    if settings.testing:
        from ..testing import (
            FakeAgent,
            FakeImplementationReviewerAgent,
            FakeOrchestratorAgent,
            FakePlannerAgent,
            FakePlanReviewerAgent,
            FakeTesterAgent,
        )

        if agent == AgentRole.PLANNER:
            return FakePlannerAgent(settings)
        if agent == AgentRole.ORCHESTRATOR:
            return FakeOrchestratorAgent(settings)
        if agent == AgentRole.TESTER:
            return FakeTesterAgent(settings)
        if agent == AgentRole.IMPLEMENTATION_REVIEWER:
            return FakeImplementationReviewerAgent(settings)
        if agent == AgentRole.PLAN_REVIEWER:
            return FakePlanReviewerAgent(settings)
        return FakeAgent(settings, agent=agent)

    from .runner import SandboxedAgent

    return SandboxedAgent(settings, store=store, agent=agent)
