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
from ..mentions import DELEGATES, mentioned
from ..messages import Answer, InvalidMessage, Message, Question, Result, Task
from ..models import AgentRole, CheckSpec
from ..steps import with_named_files

# Adds to the activity of the step that is going on, as `EventRecorder.note` does.
NoteFn = Callable[..., Awaitable[None]]


class Blocked(BaseModel):
    """A paused round: no connected account can run it at the moment."""

    reason: str
    # When the first model is available again, if only an allowance is missing.
    retry_at: datetime | None = None


# Whose results and plans each agent is given.
_READS: dict[AgentRole, tuple[str, ...]] = {
    AgentRole.ORCHESTRATOR: (
        "factory",
        AgentRole.TESTER,
        AgentRole.IMPLEMENTER,
        AgentRole.IMPLEMENTATION_REVIEWER,
    ),
    # It judges the change by the task and the human's own words.
    AgentRole.IMPLEMENTATION_REVIEWER: (),
    AgentRole.PLANNER: (AgentRole.PLAN_REVIEWER,),
    AgentRole.PLAN_REVIEWER: (AgentRole.PLANNER,),
}


def _may_read(role: AgentRole, message: Message) -> bool:
    if isinstance(message, Task):
        return message.from_ == "human" or message.to == role
    if role in DELEGATES:
        return False
    if isinstance(message, Question):
        return role == AgentRole.ORCHESTRATOR or message.from_ not in DELEGATES
    return isinstance(message, Answer) or message.from_ in _READS[role]


class AgentSend(BaseModel):
    """The typed input to one agent send.

    The graph constructs one of these per round. The information barrier is
    structural: a delegate sees the orchestrator's task and nothing else, while
    gate reports, conflicts, verdicts, and the other delegate's result go to the
    orchestrator alone.
    """

    # The messages of earlier steps this round works on, by their files, oldest first.
    received: dict[str, Message] = Field(default_factory=dict)
    # Orchestrator: what a delegate changed before it asked its open question.
    changed_before_asking: list[str] = Field(default_factory=list)
    # Implementation reviewer: the file with the whole change of the run; None
    # when it changed nothing.
    diff: str | None = None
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

    def result_from(self, sender: str) -> Result | None:
        """The newest result of this agent; a question it asked is none."""
        found = [
            item
            for item in self.received.values()
            if isinstance(item, Result) and item.from_ == sender
        ]
        return max(found, key=lambda item: item.step, default=None)

    @property
    def newest_result(self) -> Result | None:
        """How the last step ended that this round follows on."""
        found = [item for item in self.received.values() if isinstance(item, Result)]
        return max(found, key=lambda item: item.step, default=None)

    @property
    def open_question(self) -> Question | None:
        """What a delegate asked the orchestrator and still waits for."""
        asked = [
            item
            for item in self.received.values()
            if isinstance(item, Question) and item.from_ in DELEGATES
        ]
        return asked[0] if asked else None

    @property
    def to_pass_on(self) -> dict[AgentRole, list[str]]:
        """The files with what the human said to each delegate, which only a task can tell it."""
        said = {
            role: [
                file
                for file, item in self.received.items()
                if isinstance(item, Answer) and role in mentioned(item)
            ]
            for role in DELEGATES
        }
        return {role: files for role, files in said.items() if files}

    @property
    def files(self) -> list[str]:
        """Everything the agent is given, by its place among the run's steps."""
        return [*with_named_files(self.received), *([self.diff] if self.diff else [])]

    def for_role(self, role: AgentRole) -> AgentSend:
        """The view of this input allowed to cross into `role`'s session."""
        update: dict = {
            "received": {
                file: message
                for file, message in self.received.items()
                if _may_read(role, message)
            }
        }
        if role != AgentRole.ORCHESTRATOR:
            update["changed_before_asking"] = []
        if role in (AgentRole.IMPLEMENTER, AgentRole.PLANNER):
            update["checks"] = []
        if role != AgentRole.IMPLEMENTATION_REVIEWER:
            update["diff"] = None
        return self.model_copy(update=update)


class Violation(BaseModel):
    """A rule that an agent broke, and what it has to do instead."""

    message: str
    rule: Literal["outside_view", "invalid_result", "commit_during_conflict"] = "invalid_result"
    file: str | None = None


class AgentFailure(BaseModel):
    """One round without a usable message.

    `error`: it failed. `blocked`: no account can run it now. `invalid`: the
    agent broke a rule, such as handing in nothing valid.
    """

    status: Literal["error", "blocked", "invalid"] = "error"
    agent: AgentRole
    error: str = Field(min_length=1, max_length=20_000)
    # When a blocked round can go on, if that only takes time.
    retry_at: datetime | None = None
    # What makes a round invalid.
    violations: list[Violation] = Field(default_factory=list)


def refused(agent: AgentRole, violations: list[Violation]) -> AgentFailure:
    """A round that broke these rules, however good the rest of it is."""
    error = "\n".join(violation.message for violation in violations)
    return AgentFailure(
        status="invalid", agent=agent, error=error[:20_000], violations=violations
    )


def not_valid(agent: AgentRole, exc: InvalidMessage) -> AgentFailure:
    return refused(agent, [Violation(message=error) for error in exc.errors])


# What an agent handed in, or why there is nothing.
AgentResult = Message | AgentFailure


class AgentRunner(Protocol):
    agent: AgentRole

    async def send(self, *, request: AgentSend, note: NoteFn) -> AgentResult: ...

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
