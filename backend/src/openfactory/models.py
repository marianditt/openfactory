"""Domain models and enums shared by the API, store, and worker."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


def utcnow() -> datetime:
    return datetime.now(UTC)


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    NEEDS_INPUT = "needs_input"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES = {RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}


class InterruptKind(StrEnum):
    AGENT_QUESTION = "agent_question"
    GRAPH_DECISION = "graph_decision"
    PR_REVIEW = "pr_review"


class InterruptStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    CANCELLED = "cancelled"


class RunCreate(BaseModel):
    task: str = Field(min_length=1, max_length=20_000)
    repo: str | None = None
    issue: str | None = None


class Run(BaseModel):
    id: str
    status: RunStatus
    task: str
    repo: str | None = None
    issue: str | None = None
    branch: str | None = None
    commit_sha: str | None = None
    base_sha: str | None = None
    plan: str | None = None
    summary: str | None = None
    error: str | None = None
    pr_url: str | None = None
    pr_number: int | None = None
    pr_state: str | None = None
    merged_sha: str | None = None
    awaiting_interrupt_id: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None

    # Internal worker bookkeeping; never serialized to clients.
    resume: bool = Field(default=False, exclude=True)
    resume_interrupt_id: str | None = Field(default=None, exclude=True)


class Event(BaseModel):
    id: int
    run_id: str
    seq: int
    type: str
    level: str = "info"
    message: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class Interrupt(BaseModel):
    id: str
    run_id: str
    kind: InterruptKind
    title: str
    body: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    status: InterruptStatus = InterruptStatus.PENDING
    response: str | None = None
    created_at: datetime
    answered_at: datetime | None = None


class InterruptResponse(BaseModel):
    response: str = Field(min_length=1, max_length=20_000)


class DiffResponse(BaseModel):
    diff: str
    files: list[str] = Field(default_factory=list)


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str
    agent: str = "opencode"
    model: str
    planner_model: str
    model_connector: str


class PublicConfig(BaseModel):
    agent: str = "opencode"
    model: str
    planner_model: str
    sandbox_enabled: bool
    model_connector: str
    model_requires_key: bool = True
    repo_connector: str = "github"
    repo_default: str | None = None
    github_configured: bool = False
    pr_review: bool = False
    virtual_keys: bool = False
