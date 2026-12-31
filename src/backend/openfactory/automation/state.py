"""LangGraph state for a run.

What came out of a step stays in its folder (`steps`), and state names the
file, such as `0003-orchestrator/out/task.json`. Every other
field is the domain model itself, never its dict shape: the
checkpointer serializes Pydantic models natively, and a resumed thread
reads exactly what the graph wrote. Runs checkpointed before a field became
typed are not migrated — an upgrade cancels in-flight runs rather than
carrying stale shapes forward.
"""

from __future__ import annotations

from typing import TypedDict

from ..agents.base import Blocked
from ..models import BrokenRule, IssueLink


class RunState(TypedDict, total=False):
    run_id: str
    task: str
    repo: str | None
    issue: str | None
    workspace: str
    # The base the run's work is judged against: the commit `prepare` checked
    # out, refreshed by the gate whenever a rebase moves the run branch onto
    # a newer tip. Every later diff — the commit's, the API's — is computed from
    # the latest value.
    base_sha: str | None
    # Pending question to the human: its file, which role's session asked it,
    # and the files of what the human said and no agent has read yet. An answer
    # always returns to the asking role's own session — the same `send`, the
    # same conversation — so the checkpoint carries the routing across the
    # pause. `question_agent` is both the role and the node: every agent node
    # is named for the role that runs it. A remark beside a decision rides the
    # same channel to the next agent that decides something; the delegates
    # never read it.
    question: str | None
    answers: list[str]
    question_agent: str | None
    # What the orchestrator decided: which role runs next (`tester`,
    # `implementer`), or `commit`.
    delegate: str | None
    # The file of the task that is the delegate's whole instruction.
    delegate_task: str | None
    # The file of the orchestrator's last commit message, applied by `commit`
    # and, for the pull request, by `publish`.
    commit_order: str | None
    # The file of the last completed delegate round's result. Consumed and
    # cleared by the next `orchestrator` round; no other role receives it.
    delegate_result: str | None
    # The file of what a delegate asked the orchestrator. It stays until that
    # delegate gets its next task: through questions to the human, rounds of the
    # other delegate, and escalations. No commit is accepted meanwhile.
    open_question: str | None
    # What that delegate had changed before it asked.
    changed_before_asking: list[str]
    # The workspace before a delegate's round that has to be repeated, as path
    # to content hash: what it already changed still counts as its own.
    round_baseline: dict[str, str] | None
    summary: str | None
    # Files the run changed, as of its latest commit. A gate rebase that
    # rewrites the run commit refreshes them against the moved base so the
    # recorded diff metadata never points at commits that no longer exist.
    changed_files: list[str]
    # The file with the whole change of the run, for the implementation reviewer.
    diff: str | None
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
    # The file of the human's answer, whose remark is posted on the pull request.
    review_answer: str | None
    error: str | None
    # Why the current round is paused without the agent having asked anything:
    # no account can run it. The round's inputs stay in state meanwhile.
    blocked: Blocked | None
    # The file of the failed gate's result, waiting for the orchestrator, and
    # which stage ("precommit" | "quality" | "prepush") it judged.
    gate_result: str | None
    check_stage: str | None
    # Docker could not run the checks: the report goes to the human instead
    # of the orchestrator.
    checks_unavailable: bool
    # The gates run again after a grant of exceptions: a failure counts no
    # attempt and goes back to the human. The next agent round ends this.
    gate_rerun: bool
    # The file of a stopped rebase's result, waiting for the orchestrator to
    # decide which delegate resolves it.
    conflict: str | None
    # An agent broke a rule twice. The run goes straight to the escalation, and
    # the human's Continue clears only this and counts nothing.
    broken_rule: BrokenRule | None
    # Where a surgical escalation Continue returns: after a broken rule, or
    # `rebase` to try checks that could not start again.
    # Otherwise it is the hub.
    escalation_return: str | None
    # Automatic loop-backs since the run began or the human last chose
    # Continue: failed checks, failed tests, implementation reviewer rejections, and stopped
    # rebases all count. Reaching `attempts` asks the human. A clarifying
    # question never touches this counter, and neither does a gate round that
    # made progress: one with fewer problems than its gate ever had. A gate's
    # first pass sets it to 0 (`passed_gates`).
    attempts: int
    # The gates (`checks`, `quality`, `tests`) that have passed, in order of
    # first pass. Nothing is recorded while `resume_verify`,
    # `unworked_since_accept`, or `gate_rerun` is set.
    passed_gates: list[str]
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
    # The file of a rejecting verdict. The orchestrator's next round consumes
    # it, so no stale verdict is worked on twice.
    review_result: str | None
    # Set by the runner (with a `commit` checkpoint) when a run cancelled at
    # escalation is resumed for verification: the thread re-enters at `rebase`
    # and the attempt count is kept, so a failing gate escalates again
    # immediately instead of buying another fix round. The next tester or
    # implementer round ends this.
    resume_verify: bool
    # The human accepted problems and no tester or implementer has worked on
    # the change since: a passing gate is neither recorded nor resets
    # `attempts`. The next tester or implementer round ends this.
    unworked_since_accept: bool
    # Plan workflow: the file of the plan the planner handed in, and the
    # links the issue tracker returned after filing one issue per task.
    plan: str | None
    issue_links: list[IssueLink] | None
    # The human's confirmation of the proposed plan (a PLAN choice).
    plan_decision: str | None
    # The file of the answer that files it, whose remark is added to every issue.
    plan_answer: str | None
    # The file of the plan reviewer's rejection, waiting for the planner.
    plan_review: str | None
    # Plan reviewer rejections since the run began or the human last chose
    # Continue. Reaching `attempts` asks the human.
    plan_rejections: int
