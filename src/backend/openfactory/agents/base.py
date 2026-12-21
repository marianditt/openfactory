"""Agent runner interface, session handles, and result protocol.

An agent runner owns one persistent OpenCode session per (run, agent) —
the runner is role-specific, and a run keeps one session per role, so no
agent ever continues another agent's conversation:

- ``open`` creates (or reattaches to) the on-disk session and returns a small
  handle that is safe to keep in LangGraph state.
- ``send`` continues that session with a message — the initial task, a
  clarification answer, a failing check report, or a rebase-conflict report —
  each time in a fresh sandbox container that mounts the same session
  directory.
- ``close`` revokes the session's gateway key and deletes the session state;
  ``close_run`` does the same for every agent session the run opened.

The deterministic test agent lives in ``openfactory.testing`` and implements
the same protocol without Docker.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from ..config import Settings

EmitFn = Callable[..., Awaitable[None]]

# The agents the factory runs, one per workflow role. The name is the key for
# the per-agent model override (`agent_settings` in the database), for the
# built-in skill the bundle injects and the cockpit displays read-only, and
# for the run's per-(run, agent) session: one persistent session per role, so
# no agent ever continues another agent's conversation.
IMPLEMENTER = "implementer"
PLANNER = "planner"
DRAFTER = "drafter"
TESTER = "tester"
REVIEWER = "reviewer"


@dataclass
class AgentHandle:
    """A small, checkpointable reference to a persistent agent session.

    Only identifiers live here — never secrets — so LangGraph can checkpoint
    the handle and a restarted backend can reattach through the instance
    directory on disk. ``instance_id`` is the run id: the session itself is
    per-(run, agent), and ``agent`` selects which of the run's instances the
    handle names — one session per role, so no agent ever continues another
    agent's conversation. ``attempts`` counts the fix rounds the agent has
    used for the current failing gate.
    """

    instance_id: str
    session_id: str
    attempts: int = 0
    agent: str = IMPLEMENTER

    def to_dict(self) -> dict:
        return {
            "instance_id": self.instance_id,
            "session_id": self.session_id,
            "attempts": self.attempts,
            "agent": self.agent,
        }

    @classmethod
    def from_dict(cls, value: dict | None) -> AgentHandle | None:
        if not isinstance(value, dict) or not value.get("instance_id"):
            return None
        try:
            attempts = int(value.get("attempts") or 0)
        except (TypeError, ValueError):
            attempts = 0
        return cls(
            instance_id=str(value["instance_id"]),
            session_id=str(value.get("session_id") or ""),
            attempts=attempts,
            agent=str(value.get("agent") or IMPLEMENTER),
        )


@dataclass
class ConflictReport:
    """A rebase onto the latest base that stopped with conflicts.

    The stopped rebase is left in place, so the workspace files already carry
    both sides of every conflict; this report is everything the agent needs
    to resolve them: the base the run was moving onto (``base_branch`` /
    ``base_sha``), where the run branch still sits (``head_sha``), the
    conflicted paths, and the mover's own message. The agent resolves by
    editing files alone — the automation owns staging and continuing the
    rebase once the session replies.
    """

    base_branch: str | None = None
    base_sha: str | None = None
    head_sha: str | None = None
    conflicts: list[str] = field(default_factory=list)
    output: str = ""


@dataclass
class AgentResult:
    status: str = "done"  # question | done | error | rate_limited
    text: str = ""
    question: str | None = None
    summary: str | None = None
    changed_files: list[str] = field(default_factory=list)
    # Planner sends only: the plan's goal title, its brief outline, and the
    # proposed items (title, contribution) as emitted in the result protocol.
    goal_title: str | None = None
    plan: str | None = None
    items: list[dict] = field(default_factory=list)
    # Drafter sends only: the structured implementation plan (goal,
    # interfaces, acceptance_criteria, steps, known_bugs, and optional
    # guidance-only pseudo_code) as emitted in the result protocol. The
    # draft node validates the whole plan at once — an unshaped plan fails
    # the run rather than silently dropping a step.
    implementation_plan: dict | None = None
    # Reviewer sends only: the binary verdict and, on rejection, the
    # structured feedback with one section per relay agent. The review
    # node validates the whole verdict at once — a missing boolean, a
    # missing section, or an all-"none" rejection fails the run rather
    # than silently looping without content.
    approved: bool | None = None
    feedback: dict | None = None
    error: str | None = None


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
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        # The drafter's validated plan, when the send's role works from one.
        # The code node passes it so the implementer's first-round prompt
        # carries the plan; fix and conflict rounds keep their own report
        # prompts, and the plan-owning roles never receive one.
        implementation_plan: dict | None = None,
        # The reviewer's rejection section addressed to this role, when a
        # rejection's relay reaches it. The literal word "none" means the
        # role runs because an earlier section was actionable, not because
        # anything is addressed to it; None means this round is not a
        # rejection relay round at all.
        review_feedback: str | None = None,
        # The run's diff against its base, when the send's role judges the
        # change (the reviewer); the roles that build the change never
        # receive one.
        diff: str | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult: ...

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        """Revoke the session key and delete the session state. Idempotent."""

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        """Close every agent session of a run. Idempotent.

        The runner close paths call this after the handles they hold, so a
        session the graph opened but never checkpointed — a crash between
        the two — is still cleaned up, for every agent the run touched.
        """


def get_agent_runner(settings: Settings, store=None, *, agent: str = IMPLEMENTER) -> AgentRunner:
    # Production always runs the sandboxed OpenCode agent. The deterministic
    # test agents live in ``openfactory.testing`` and are only reachable when a
    # test explicitly enables the test factory. The store (optional) carries
    # runtime-editable per-agent settings such as the model override.
    if settings.testing:
        from ..testing import (
            FakeAgent,
            FakeDrafterAgent,
            FakePlannerAgent,
            FakeReviewerAgent,
            FakeTesterAgent,
        )

        if agent == PLANNER:
            return FakePlannerAgent(settings)
        if agent == DRAFTER:
            return FakeDrafterAgent(settings)
        if agent == TESTER:
            return FakeTesterAgent(settings)
        if agent == REVIEWER:
            return FakeReviewerAgent(settings)
        return FakeAgent(settings, agent=agent)

    from .opencode import OpenCodeAgent

    return OpenCodeAgent(settings, store=store, agent=agent)
