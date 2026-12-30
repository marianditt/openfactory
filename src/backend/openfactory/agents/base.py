"""What an agent is sent, and what comes back.

An agent runner is role-specific. It keeps one conversation per (run, agent),
so no agent ever continues another's:

- ``send`` continues that conversation with one typed `AgentSend` — the
  initial task, a clarification answer, a failing check report, or a
  rebase-conflict report — each time in a fresh sandbox container.
- ``close_run`` deletes every conversation of a run.

An agent hands in one message (`messages`) through a tool of its role
(`tools`). A round without a usable one is an `AgentFailure`.

The deterministic test agents live in ``openfactory.testing`` and implement
the same protocol without Docker.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from ..config import Settings
from ..messages import Message, Question, Task
from ..models import AgentRole, CheckSpec

EmitFn = Callable[..., Awaitable[None]]


class Blocked(BaseModel):
    """A paused round: no connected account can run it at the moment."""

    # When the first model is available again, if only an allowance is missing.
    retry_at: datetime | None = None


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


class HumanAnswer(BaseModel):
    """What the human told one agent of the run, and what they were asked."""

    asker: str
    question: str
    answer: str


# Whose messages each agent is given. The implementation reviewer gets none: it
# judges the change by the task and the human's own words.
_READS: dict[AgentRole, tuple[AgentRole, ...]] = {
    AgentRole.ORCHESTRATOR: (
        AgentRole.TESTER,
        AgentRole.IMPLEMENTER,
        AgentRole.IMPLEMENTATION_REVIEWER,
    ),
    AgentRole.TESTER: (AgentRole.ORCHESTRATOR,),
    AgentRole.IMPLEMENTER: (AgentRole.ORCHESTRATOR,),
    AgentRole.IMPLEMENTATION_REVIEWER: (),
    AgentRole.PLANNER: (AgentRole.PLAN_REVIEWER,),
    AgentRole.PLAN_REVIEWER: (AgentRole.PLANNER,),
}


class AgentSend(BaseModel):
    """The typed input to one agent send.

    The graph constructs one of these per round. The information barrier is
    structural: a delegate sees the orchestrator's task and nothing else, while
    gate reports, conflicts, verdicts, and the other delegate's result go to the
    orchestrator alone.
    """

    task: str
    # The messages of earlier steps this round works on, by their files.
    received: dict[str, Message] = Field(default_factory=dict)
    answer: str | None = None
    # The failed gate round to act on; its report stays in files (`gate_reports`).
    check_report: str | None = None
    conflict_report: ConflictReport | None = None
    # Orchestrator: what a delegate changed before it asked its open question.
    changed_before_asking: list[str] = Field(default_factory=list)
    diff: str | None = None
    # Implementation reviewer: everything the human answered in this run, oldest first,
    # whichever agent asked. Their decisions can change what the prompt asks.
    human_answers: list[HumanAnswer] = Field(default_factory=list)
    # Plan reviewer: what the human said so far.
    interview: list[str] = Field(default_factory=list)
    # The commands that judge the change. The implementer never learns them:
    # it works to its task, not to its measurement.
    checks: list[CheckSpec] = Field(default_factory=list)
    # Why the previous attempt at this round was not accepted. It is from the
    # factory, never in the human's voice.
    correction: str | None = None
    # What an earlier, interrupted attempt at this same round already changed.
    unfinished: list[str] = Field(default_factory=list)
    workspace: Path
    run_id: str = ""
    # The number of the step this round belongs to.
    step: int = 1

    def message_from(self, *senders: AgentRole) -> Message | None:
        """The newest message of these agents among the received ones."""
        found = [item for item in self.received.values() if item.from_ in senders]
        return max(found, key=lambda item: item.step, default=None)

    @property
    def open_question(self) -> Question | None:
        """What a delegate asked the orchestrator and still waits for."""
        asked = [item for item in self.received.values() if isinstance(item, Question)]
        return asked[0] if asked else None

    def for_role(self, role: AgentRole) -> AgentSend:
        """The view of this input allowed to cross into `role`'s session."""
        received = {
            file: message
            for file, message in self.received.items()
            if message.from_ in _READS[role]
            and not (isinstance(message, Task) and message.to != role)
        }
        update: dict = {"received": received}
        if role != AgentRole.ORCHESTRATOR:
            update |= {
                "check_report": None,
                "conflict_report": None,
                "changed_before_asking": [],
            }
        if role in (AgentRole.TESTER, AgentRole.IMPLEMENTER):
            # The human's words reach a delegate only through its task.
            update["answer"] = None
        if role in (AgentRole.IMPLEMENTER, AgentRole.PLANNER):
            update["checks"] = []
        if role != AgentRole.IMPLEMENTATION_REVIEWER:
            update |= {"diff": None, "human_answers": []}
        if role != AgentRole.PLAN_REVIEWER:
            update["interview"] = []
        return self.model_copy(update=update)


class AgentFailure(BaseModel):
    """One round without a usable message.

    `error`: it failed. `blocked`: no account can run it now. `invalid`: the
    agent handed in nothing, or nothing valid.
    """

    status: Literal["error", "blocked", "invalid"] = "error"
    agent: AgentRole
    error: str = Field(min_length=1, max_length=20_000)
    # When a blocked round can go on, if that only takes time.
    retry_at: datetime | None = None


# What an agent handed in, or why there is nothing.
AgentResult = Message | AgentFailure


class AgentRunner(Protocol):
    agent: AgentRole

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
