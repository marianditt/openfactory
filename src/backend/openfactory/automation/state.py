"""LangGraph state for a run.

Every field is the domain model itself, never its dict shape: the
checkpointer serializes Pydantic models natively, and a resumed thread
reads exactly what the graph wrote. Runs checkpointed before a field became
typed are not migrated — an upgrade cancels in-flight runs rather than
carrying stale shapes forward.
"""

from __future__ import annotations

from typing import TypedDict

from ..agents.base import (
    Blocked,
    ConflictReport,
    DelegateQuestion,
    DelegateResult,
)
from ..models import (
    CommitDecision,
    DelegateDecision,
    ImplementationReviewFeedback,
    IssueLink,
    PlanProposal,
    ProtocolBreach,
    ViewViolation,
)


class RunState(TypedDict, total=False):
    run_id: str
    task: str
    repo: str | None
    issue: str | None
    workspace: str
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
    # Pending question to the human: which role's session asked it, the question
    # itself, and the human's answer once given. An answer always returns to
    # the asking role's own session — the same `send`, the same
    # conversation — so the checkpoint carries the routing across the pause.
    # `question_agent` is both the role and the node: every agent node is
    # named for the role that runs it. A remark beside a decision rides the
    # same channel to the next agent that decides something; the delegates
    # never read it.
    question: str | None
    answer: str | None
    question_agent: str | None
    # The orchestrator's validated delegate decision: which role runs next
    # (`tester`, `implementer`, or `commit`) and the relayed brief that is a
    # delegate's whole input — or, for `commit`, the structured commit
    # instruction the automation applies. Validated whole by the
    # `orchestrator` node; no plan or raw report rides the checkpoint into a
    # delegate's session, and a commit decision never rides past an
    # unresolved rebase conflict.
    delegate: DelegateDecision | None
    brief: str | None
    # The structured commit instruction of the orchestrator's `commit`
    # decision: the commit message, the version impact, and the merge
    # request's title and description. Stashed by `orchestrator`, applied by
    # `commit` (message) and `publish` (title/description/version).
    commit_decision: CommitDecision | None
    # The last completed delegate round's report-back — which role ran, the
    # summary the agent authored (its context for the orchestrator and any
    # follow-up round), and the changed paths the factory derived from the
    # workspace diff, never reported by the agent. Set by `tester` /
    # `implementer`, consumed and cleared by the next `orchestrator` round;
    # no role other than the orchestrator ever receives it.
    delegate_result: DelegateResult | None
    # What a delegate asked the orchestrator. It stays until that delegate gets
    # its next brief: through questions to the human, rounds of the other
    # delegate, and escalations. No commit is accepted meanwhile.
    open_question: DelegateQuestion | None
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
    # The human's remark beside it, posted as a comment on the pull request.
    review_remark: str | None
    error: str | None
    # Why the current round is paused without the agent having asked anything:
    # no account can run it. The round's inputs stay in state meanwhile.
    blocked: Blocked | None
    # The failed gate round waiting for the orchestrator, by its id, and which
    # stage ("precommit" | "quality" | "prepush") it judged. What the gate
    # found stays in the round's files (`gate_reports`).
    check_report: str | None
    check_stage: str | None
    # Docker could not run the checks: the report goes to the human instead
    # of the orchestrator.
    checks_unavailable: bool
    # The unexcepted findings of the last failed quality gate, offered to the
    # human at its escalation.
    quality_findings: list[dict]
    # The gates run again after a grant of exceptions: a failure counts no
    # attempt and goes back to the human. The next agent round ends this.
    gate_rerun: bool
    # A stopped rebase's conflict report, waiting for the orchestrator to
    # decide which delegate resolves it.
    conflict_report: ConflictReport | None
    # The orchestrator chose commit while that conflict was unresolved.
    # The commit is never executed: the flag routes the round to the
    # escalation at once — first violation, nothing counted — and the
    # human's Continue clears it with the conflict still in place.
    conflict_ignored: bool
    # A delegate's derived file changes crossed its role view (source
    # content from the tester, test content from the implementer). The
    # round is never accepted: the violation routes straight to the
    # escalation at once — nothing counted — and the human's Continue
    # clears only this flag with the offending files still in place.
    view_violation: ViewViolation | None
    # A role's done payload could not satisfy its closed decision contract
    # even after one in-session correction. Nothing is guessed and the run
    # never fails: this record routes straight to the escalation — first
    # violation, nothing counted — and the human's Continue clears only
    # this flag, returning to the role that breached.
    protocol_breach: ProtocolBreach | None
    # Where a surgical escalation Continue returns: the role that breached
    # the result protocol (`orchestrator` or `implementation_reviewer`), or `rebase` to try
    # checks that could not start again. Otherwise it is the hub.
    escalation_return: str | None
    # Automatic loop-backs since the run began or the human last chose
    # Continue: failed checks, failed tests, implementation reviewer rejections, and stopped
    # rebases all count. Reaching `attempts` asks the human. A clarifying
    # question never touches this counter, and neither does a gate round that
    # made progress: one with fewer problems than its gate ever had.
    attempts: int
    # The fewest problems each gate has found so far, by its name.
    fewest_problems: dict[str, int]
    # Delegate rounds per role since the orchestrator last chose commit (or
    # the human last chose Continue at an escalation): each finished
    # tester / implementer round increments its role's counter, also one that
    # ended with a question. Passing the same `attempts` bound on either
    # counter — above it — escalates: the orchestrator that never commits
    # cannot loop the relay forever, and neither can a delegate that keeps
    # asking. The counters reset the moment the orchestrator chooses commit.
    tester_rounds: int
    implementer_rounds: int
    # The `implementation_reviewer`'s binary verdict on the run's diff:
    # true publishes, false re-enters the orchestrator. A question round
    # never touches it — asking is not a verdict.
    review_approved: bool
    # A rejection's structured feedback: one actionable section per delegate
    # role — `tester`, `implementer` — with the explicit word "none" where a
    # role has nothing to address. It rides the checkpoint into the
    # orchestrator's rejection round and is spent there, so no delegate ever
    # re-consumes stale feedback.
    review_feedback: ImplementationReviewFeedback | None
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
    # The human's remark beside it, added to every filed issue.
    plan_remark: str | None
    # The plan reviewer's feedback, waiting for the planner's next round.
    plan_feedback: str | None
    # Plan reviewer rejections since the run began or the human last chose
    # Continue. Reaching `attempts` asks the human.
    plan_rejections: int
    # The human's answers and revision notes, which the plan reviewer judges with.
    interview_log: list[str]
