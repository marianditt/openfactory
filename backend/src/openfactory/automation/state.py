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
    # The run's head commit. A gate rebase after `commit` replaces it with the
    # rewritten sha, so a prepush move can never leave a stale commit SHA in
    # the run's record.
    commit_sha: str | None
    pr_url: str | None
    pr_number: int | None
    pr_state: str | None
    merged_sha: str | None
    review_decision: str | None
    error: str | None
    # Persistent agent session: a small handle (instance id, session id, fix
    # attempts) that survives restarts because the session itself lives on
    # disk. The same session takes the initial task, clarification answers,
    # failing-check fix rounds, and rebase-conflict resolution rounds — the
    # latter bounded separately, per rebase, by `checks_attempts`. Never put
    # secrets here — the checkpointer stores this state.
    agent_handle: dict | None
    # A failing gate report waiting to be sent back into the session, and
    # which stage ("checks" | "test") produced it.
    check_report: str | None
    check_stage: str | None
    # Which gate the next explicit rebase/checks round belongs to.
    gate_stage: str | None
    # Plan workflow: the drafts the planner proposed (title, body, cluster)
    # and the links the issue tracker returned after filing them.
    issue_drafts: list[dict] | None
    issue_links: list[dict] | None
    # The human's confirmation of the proposed breakdown (a PLAN choice).
    plan_decision: str | None
