"""Agent runner interface, session handles, and result protocol.

An agent runner owns one persistent OpenCode session per (run, agent) —
the runner is role-specific, and a run keeps one session per role, so no
agent ever continues another agent's conversation:

- ``open`` creates (or reattaches to) the on-disk session and returns a small
  handle that is safe to keep in LangGraph state.
- ``send`` continues that session with one typed `AgentSend` — the initial
  task, a clarification answer, a failing check report, or a rebase-conflict
  report — each time in a fresh sandbox container that mounts the same
  session directory.
- ``close`` revokes the session's gateway key and deletes the session state;
  ``close_run`` does the same for every agent session the run opened.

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
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field

from ..config import Settings
from ..models import DelegateDecision, PlanProposal, ReviewFeedback

EmitFn = Callable[..., Awaitable[None]]


class AgentRole(StrEnum):
    """The agents the factory runs, one per workflow role.

    The name is the key for the per-agent model override (`agent_settings` in
    the database), for the built-in skill the bundle injects and the cockpit
    displays read-only, for the run's per-(run, agent) session, and — since
    every agent node in the graph is named for the role that runs it — for
    the phase the run's event stream carries.
    """

    IMPLEMENTER = "implementer"
    PLANNER = "planner"
    ORCHESTRATOR = "orchestrator"
    TESTER = "tester"
    REVIEWER = "reviewer"


class AgentHandle(BaseModel):
    """A small, checkpointable reference to a persistent agent session.

    Only identifiers live here — never secrets — so LangGraph can checkpoint
    the handle and a restarted backend can reattach through the instance
    directory on disk. ``instance_id`` is the run id: the session itself is
    per-(run, agent), and ``agent`` selects which of the run's instances the
    handle names — one session per role, so no agent ever continues another
    agent's conversation.
    """

    instance_id: str
    session_id: str = ""
    agent: AgentRole = AgentRole.IMPLEMENTER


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


class AgentSend(BaseModel):
    """The typed input to one agent send.

    The graph constructs one of these per round. Every field is validated at
    the boundary, and the information barrier is structural: `brief` is the
    only round-specific payload a delegate sees, while raw check reports,
    reviewer feedback, conflict reports, and the previous delegate's result
    go to the orchestrator alone.
    """

    task: str
    answer: str | None = None
    check_report: str | None = None
    conflict_report: ConflictReport | None = None
    brief: str | None = None
    review_feedback: str | None = None
    # The previous delegate round's report-back — the only trace of that
    # round the orchestrator receives, and one no other role may see.
    delegate_result: DelegateResult | None = None
    diff: str | None = None
    # A factory-generated protocol correction for the role whose previous
    # result line failed its contract (ADR 0032). It rides the inbox like
    # the human's answer does, but it is never from the human: the graph
    # sets it immediately before the target role's own correction send,
    # so no other role's runner ever receives it.
    correction: str | None = None
    workspace: Path
    repo_context: str
    run_id: str = ""

    def for_role(self, role: AgentRole) -> AgentSend:
        """The view of this input allowed to cross into `role`'s session."""
        if role == AgentRole.ORCHESTRATOR:
            return self
        if role == AgentRole.REVIEWER:
            return self.model_copy(
                update={
                    "check_report": None,
                    "conflict_report": None,
                    "brief": None,
                    "review_feedback": None,
                    "delegate_result": None,
                }
            )
        # Delegates (tester, implementer) and the planner receive only the
        # relayed brief and their clarification answer — never raw reports
        # and never another delegate's result.
        return self.model_copy(
            update={
                "check_report": None,
                "conflict_report": None,
                "review_feedback": None,
                "delegate_result": None,
                "diff": None,
            }
        )


class AgentResultDone(BaseModel):
    """The typed payload of a `done` agent result, discriminated by `agent`.

    An agent's result is one contract: the status plus exactly the payload
    its role is allowed to produce. The graph validates the whole payload
    (`DelegateDecision`, `ReviewFeedback`, `PlanProposal`, or changed paths)
    before any of it reaches state or another agent.
    """

    agent: AgentRole
    summary: str | None = None
    changed_files: list[str] = Field(default_factory=list)
    # Orchestrator: a validated `DelegateDecision` (role + brief).
    delegate: DelegateDecision | None = None
    # Reviewer: a binary verdict and, on rejection, shaped feedback.
    approved: bool | None = None
    feedback: ReviewFeedback | None = None
    # Planner: a validated `PlanProposal` (goal_title, plan, items).
    proposal: PlanProposal | None = None

    def completed(self) -> bool:
        """The role's done payload is complete and internally consistent."""
        if self.agent == AgentRole.ORCHESTRATOR:
            return self.delegate is not None
        if self.agent == AgentRole.REVIEWER:
            if self.approved is None:
                return False
            return self.approved or self.feedback is not None
        if self.agent == AgentRole.PLANNER:
            return self.proposal is not None
        return True


class AgentQuestion(BaseModel):
    """One agent round that ends asking the human exactly one question.

    The question is the round's whole payload: the answer returns to this
    agent's own session through the role-tagged clarify interrupt.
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
    """One agent round that failed, or stayed rate-limited past its retries."""

    status: Literal["error", "rate_limited"]
    agent: AgentRole
    error: str = Field(min_length=1, max_length=20_000)
    text: str = ""


# One agent result, discriminated by its closed status set. Constructing a
# result that is none of these three shapes is a type error, not a runtime
# surprise the graph has to police.
AgentResult = Annotated[
    AgentQuestion | AgentDone | AgentFailure, Field(discriminator="status")
]


class AgentRunner(Protocol):
    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        """Create or reattach the run's persistent session; return its handle.

        The runner is role-specific, so the session it opens is the run's
        instance for *its* agent — a run keeps one session per agent, and
        no role ever reattaches another role's session.
        """

    async def send(
        self,
        handle: AgentHandle,
        *,
        request: AgentSend,
        emit: EmitFn,
    ) -> AgentResult: ...


def get_agent_runner(
    settings: Settings, store=None, *, agent: AgentRole = AgentRole.IMPLEMENTER
) -> AgentRunner:
    """The runner for one factory agent role.

    Production always returns the sandboxed OpenCode runner; the
    deterministic test agents live in ``openfactory.testing`` and are only
    reachable when a test explicitly enables the test factory. The store
    (optional) carries runtime-editable per-agent settings such as the
    model override.
    """
    if settings.testing:
        from ..testing import (
            FakeAgent,
            FakeOrchestratorAgent,
            FakePlannerAgent,
            FakeReviewerAgent,
            FakeTesterAgent,
        )

        if agent == AgentRole.PLANNER:
            return FakePlannerAgent(settings)
        if agent == AgentRole.ORCHESTRATOR:
            return FakeOrchestratorAgent(settings)
        if agent == AgentRole.TESTER:
            return FakeTesterAgent(settings)
        if agent == AgentRole.REVIEWER:
            return FakeReviewerAgent(settings)
        return FakeAgent(settings, agent=agent)

    from .opencode import OpenCodeAgent

    return OpenCodeAgent(settings, store=store, agent=agent)
