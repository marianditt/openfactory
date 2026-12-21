"""LangGraph state for a run."""

from __future__ import annotations

from typing import TypedDict


class RunState(TypedDict, total=False):
    run_id: str
    task: str
    repo: str | None
    issue: str | None
    workspace: str
    repo_context: str | None
    # The selected issue's full text, pulled by `prepare` with the
    # backend-owned token. When set, it — not the short task label — is the
    # agent prompt: selecting an issue is a dispatch entry point, and the
    # agent never has the GitHub access that pulled it.
    issue_text: str | None
    # The base the run's work is judged against: the commit `prepare` checked
    # out, refreshed by the gate whenever a rebase moves the run branch onto a
    # newer tip. Every later diff — the commit's, the API's — is computed from
    # the latest value.
    base_sha: str | None
    question: str | None
    answer: str | None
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
    # Persistent agent session: a small handle (instance id, session id,
    # conflict attempts) that survives restarts because the session itself
    # lives on disk. The same session takes the initial task, clarification
    # answers, failing-gate fix rounds, and rebase-conflict resolution rounds
    # — the latter bounded separately, per rebase, by `checks_attempts`. Never put
    # secrets here — the checkpointer stores this state.
    agent_handle: dict | None
    # A failing gate report waiting to be sent back into the session, and
    # which stage ("precommit" | "prepush") produced it.
    check_report: str | None
    check_stage: str | None
    # Failed checks/tests rounds since the run began or the human last chose
    # Continue. Reaching escalation_threshold asks the human; rebase conflicts
    # never touch this count.
    gate_failures: int
    # Set by the runner (with a `commit` checkpoint) when a run cancelled at
    # escalation is resumed for verification: the thread re-enters at `rebase`
    # and `gate_failures` keeps its count, so a failing gate escalates again
    # immediately instead of buying another fix round.
    resume_verify: bool
    # Plan workflow: the validated proposal the planner returned (goal_title,
    # plan, items) and the links the issue tracker returned after filing one
    # issue per item.
    plan_proposal: dict | None
    issue_links: list[dict] | None
    # The human's confirmation of the proposed plan (a PLAN choice).
    plan_decision: str | None
