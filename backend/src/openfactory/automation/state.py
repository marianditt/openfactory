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
    base_sha: str | None
    question: str | None
    answer: str | None
    summary: str | None
    changed_files: list[str]
    branch: str | None
    commit_sha: str | None
    pr_url: str | None
    pr_number: int | None
    pr_state: str | None
    merged_sha: str | None
    review_decision: str | None
    error: str | None
    # Persistent agent session: a small handle (instance id, session id, fix
    # attempts) that survives restarts because the session itself lives on
    # disk. Never put secrets here — the checkpointer stores this state.
    agent_handle: dict | None
    # A failing gate report waiting to be sent back into the session, and
    # which stage ("checks" | "verify") produced it.
    check_report: str | None
    check_stage: str | None
    # Plan workflow: the drafts the planner proposed (title, body, cluster)
    # and the links the issue tracker returned after filing them.
    issue_drafts: list[dict] | None
    issue_links: list[dict] | None
    # The human's confirmation of the proposed breakdown (a PLAN choice).
    plan_decision: str | None
