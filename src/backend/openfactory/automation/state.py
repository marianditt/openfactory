"""LangGraph state for a run.

Every field is the domain model itself, never its dict shape: the
checkpointer serializes Pydantic models natively, and a resumed thread
reads exactly what the graph wrote. Runs checkpointed before a field became
typed are not migrated — an upgrade cancels in-flight runs rather than
carrying stale shapes forward.
"""

from __future__ import annotations

from typing import TypedDict

from ..agents.base import AgentHandle, ConflictReport
from ..models import DelegateDecision, IssueLink, PlanProposal, ReviewFeedback


class RunState(TypedDict, total=False):
    run_id: str
    task: str
    repo: str | None
    issue: str | None
    workspace: str
    repo_context: str | None
    # The same listing with every declared test path removed — the
    # implementer's view. The code and conflict rounds carry this one;
    # the full `repo_context` stays with the read-only roles that keep
    # the full view, and no declared test path ever reaches the
    # implementer's session through either.
    repo_context_blind: str | None
    # The tester's listing: the declared test paths alone, plus the
    # scaffold directories its globs are anchored under — no source, no
    # README, nothing else. The tester node carries this one; the
    # orchestrator's brief, never an implementation, is what its tests
    # are written against, so nothing outside the declared test paths
    # ever reaches the tester's session through it.
    repo_context_tests: str | None
    # The selected issue's full text, pulled by `prepare` with the
    # backend-owned token. When set, it — not the short task label — is the
    # agent prompt: selecting an issue is a dispatch entry point, and the
    # agent never has the GitHub access that pulled it.
    issue_text: str | None
    # The base the run's work is judged against: the commit `prepare` checked
    # out, refreshed by the gate whenever a rebase moves the run branch onto
    # a newer tip. Every later diff — the commit's, the API's — is computed from
    # the latest value.
    base_sha: str | None
    # Pending clarification: which role's session asked it, the question
    # itself, and the human's answer once given. An answer always returns to
    # the asking role's own session — the same `send`, the same
    # conversation — so the checkpoint carries the routing across the pause.
    # `question_agent` is both the role and the node: every agent node is
    # named for the role that runs it.
    question: str | None
    answer: str | None
    question_agent: str | None
    # The orchestrator's validated delegate decision: which role runs next
    # (`tester` or `implementer`) and the relayed brief that is its whole
    # input. Validated whole by the `orchestrator` node; no plan or raw
    # report rides the checkpoint into a delegate's session.
    delegate: DelegateDecision | None
    brief: str | None
    summary: str | None
    # Files the run changed, as of its latest commit. A gate rebase that
    # rewrites the run commit refreshes them against the moved base so the
    # recorded diff metadata never points at commits that no longer exist.
    changed_files: list[str]
    branch: str | None
    # The run's head commit. The post-commit rebase replaces it with the
    # rewritten sha, so a moved run never leaves a stale commit SHA in the
    # run's record.
    commit_sha: str | None
    pr_url: str | None
    pr_number: int | None
    pr_state: str | None
    merged_sha: str | None
    review_decision: str | None
    error: str | None
    # Persistent agent sessions, one per (run, agent): the typed handle for
    # each role the run opened, keyed by role name, so a clarification
    # answer returns to the session that asked and no role ever continues
    # another role's conversation. Never put secrets here — the
    # checkpointer stores this state.
    agent_handles: dict[str, AgentHandle]
    # A failing gate report waiting for the orchestrator, and which stage
    # ("precommit" | "prepush") produced it. Only the orchestrator, the
    # human's escalation decision, and the event stream see this raw report.
    check_report: str | None
    check_stage: str | None
    # A stopped rebase's conflict report, waiting for the orchestrator to
    # decide which delegate resolves it.
    conflict_report: ConflictReport | None
    # Automatic loop-backs since the run began or the human last chose
    # Continue: failed checks, failed tests, reviewer rejections, and stopped
    # rebases all count. Reaching `attempts` asks the human. A clarifying
    # question never touches this counter.
    attempts: int
    # The reviewer's binary verdict on the run's diff, set by `reviewer`:
    # true publishes, false re-enters the orchestrator. A question round
    # never touches it — asking is not a verdict.
    review_approved: bool
    # A rejection's structured feedback: one actionable section per delegate
    # role — `tester`, `implementer` — with the explicit word "none" where a
    # role has nothing to address. It rides the checkpoint into the
    # orchestrator's rejection round and is spent there, so no delegate ever
    # re-consumes stale feedback.
    review_feedback: ReviewFeedback | None
    # Set by the runner (with a `commit` checkpoint) when a run cancelled at
    # escalation is resumed for verification: the thread re-enters at `rebase`
    # and the attempt count is kept, so a failing gate escalates again
    # immediately instead of buying another fix round.
    resume_verify: bool
    # Plan workflow: the validated proposal the planner returned and the
    # links the issue tracker returned after filing one issue per item.
    plan_proposal: PlanProposal | None
    issue_links: list[IssueLink] | None
    # The human's confirmation of the proposed plan (a PLAN choice).
    plan_decision: str | None
