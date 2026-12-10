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
    plan: str | None
    question: str | None
    answer: str | None
    summary: str | None
    changed_files: list[str]
    branch: str | None
    commit_sha: str | None
    error: str | None
