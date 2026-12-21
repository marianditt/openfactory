"""Domain models and enums shared by the API, store, and worker."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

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


class RunWorkflow(StrEnum):
    """Which graph executes a run.

    `implement` is the coding pipeline; `plan` is the planner workflow — an
    agent–human interview that ends in a plan of issues filed on the work
    tracker: one issue per item, all sharing the plan's label.
    """

    IMPLEMENT = "implement"
    PLAN = "plan"


class InterruptKind(StrEnum):
    AGENT_QUESTION = "agent_question"
    GRAPH_DECISION = "graph_decision"
    PR_REVIEW = "pr_review"
    # A role-tagged clarification: the payload names which agent asked
    # (`agent`) and where its answer returns (`return_to`), so the cockpit
    # can say whose session the human is talking to. The implement workflow
    # rides this kind; the plan workflow's single-agent interview keeps
    # `agent_question`.
    CLARIFY = "clarify"


class InterruptStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    CANCELLED = "cancelled"


# Choices offered by the impl workflow's `escalation` interrupt when the agent
# cannot make a QA gate pass within the configured failed rounds. Like every
# graph decision, the human answers with one of these exact strings — the
# cockpit renders them as buttons and the respond API refuses anything else.
# They live here — not in the graph module — because the store also reads
# them: an answered escalation interrupt carrying these choices and the
# `Cancel` answer is what makes a cancelled run eligible to resume as
# verification (rebase and re-run the gates without another fix round).
GATE_CONTINUE = "Continue"
GATE_CANCEL = "Cancel"
GATE_CHOICES = [GATE_CONTINUE, GATE_CANCEL]
# Which listed choice performs a destructive action. The cockpit styles
# exactly these as danger buttons — it never guesses from the label text.
GATE_DESTRUCTIVE = [GATE_CANCEL]


class EscalationOrigin(StrEnum):
    """Which failure loop reached the escalation threshold.

    The implement workflow's escalation interrupt carries one of these as
    `origin` — a gate's stage label, or the reviewer whose rejections
    piled up — beside that loop's failure feedback, so the cockpit can
    say what the human is deciding about. The field is deliberately
    nothing like a clarify's `agent` / `return_to` routing: an
    escalation parks the whole run on one Continue-or-Cancel decision,
    never one role's session.
    """

    CHECKS = "checks"
    TESTS = "tests"
    REVIEWER = "reviewer"


class RunCreate(BaseModel):
    """One dispatch: a typed task, or a selected GitHub issue.

    `task` is the run's short label either way. With `issue` set — the issue
    entry point — the workflow pulls the issue's content and makes *that* the
    agent prompt, so the issue, not the label, is what the run implements.
    Issue selection is implement-only; the API refuses it for `plan`.
    """

    task: str = Field(min_length=1, max_length=20_000)
    repo: str | None = None
    issue: str | None = None
    workflow: RunWorkflow = RunWorkflow.IMPLEMENT


class PlanItem(BaseModel):
    """One item the planner proposes: a titled contribution to the goal.

    The planner emits items in its `OPENFACTORY_RESULT` line — one per plan
    step, in plan order. `contribution` is what the item delivers toward the
    goal, at the scope an implementer needs to start: target files or modules
    and acceptance criteria, and nothing beyond the item's own step.
    """

    title: str = Field(min_length=1, max_length=256)
    contribution: str = Field(min_length=1, max_length=20_000)


class PlanProposal(BaseModel):
    """The planner's structured result: a titled goal, its brief outline, and
    the proposed items.

    The plan workflow validates the whole proposal at once — the items are the
    steps of one outline, so a malformed item must not silently drop a step —
    and, once the human confirms, files one issue per item with the goal title
    as the grouping label.
    """

    goal_title: str = Field(min_length=1, max_length=256)
    plan: str = Field(min_length=1, max_length=20_000)
    items: list[PlanItem] = Field(min_length=1)


# One non-empty line of the drafter's plan: a criterion, a step, or a known
# bug. A blank entry is a hole in the plan, not a plan entry, so it fails
# validation instead of surviving as filler.
PlanLine = Annotated[str, Field(min_length=1, max_length=20_000)]


class PlanInterface(BaseModel):
    """One interface the drafter's plan adds or alters.

    `signature` is the function, type, module, or API; `contract` is its
    behavioral contract — inputs, outputs, side effects, error behavior —
    and `location` the module or package path an implementer or a tester
    needs to find it.
    """

    signature: str = Field(min_length=1, max_length=2000)
    contract: str = Field(min_length=1, max_length=20_000)
    location: str = Field(min_length=1, max_length=2000)


class ImplementationPlan(BaseModel):
    """The drafter's structured result: what the change accomplishes, the
    interfaces it adds or alters, the testable criteria that judge it, the
    ordered steps that reach it, and the known bugs it must not regress.

    The implement workflow validates the whole plan at once — the steps and
    criteria are one contract, so a malformed step must not silently drop
    from the plan — and the validated plan rides the checkpointed state into
    the implementer's prompt. `interfaces` may be empty when the change
    touches no new interface; `known_bugs` may be empty when none are known.
    `pseudo_code` is optional and always guidance only.
    """

    goal: str = Field(min_length=1, max_length=20_000)
    interfaces: list[PlanInterface]
    acceptance_criteria: list[PlanLine] = Field(min_length=1)
    steps: list[PlanLine] = Field(min_length=1)
    known_bugs: list[PlanLine]
    pseudo_code: str | None = Field(default=None, max_length=200_000)


class IssueLink(BaseModel):
    """One issue the factory filed on the work tracker."""

    title: str = Field(default="", max_length=256)
    url: str = Field(min_length=1, max_length=2000)
    number: int | None = None
    # The plan's grouping label — the plan's goal title — carried on every
    # issue of one plan.
    label: str | None = Field(default=None, max_length=256)


class IssuePublic(BaseModel):
    """One open issue of the connected repository, as the picker shows it.

    Title-grade by design: the issue's content is pulled by the workflow —
    with the backend-owned token — when a selected issue's run starts, never
    handed out for a list.
    """

    number: int
    title: str = ""
    url: str = ""
    labels: list[str] = Field(default_factory=list)


class Run(BaseModel):
    id: str
    status: RunStatus
    task: str
    workflow: RunWorkflow = RunWorkflow.IMPLEMENT
    repo: str | None = None
    issue: str | None = None
    # Issues filed by the plan workflow, in filing order.
    issue_links: list[IssueLink] = Field(default_factory=list)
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
    # True while a running run has been asked to stop: nodes honor it on entry
    # and the runner's watcher interrupts mid-node.
    cancel_requested: bool = False
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None

    # Internal worker bookkeeping; never serialized to clients.
    resume: bool = Field(default=False, exclude=True)
    resume_interrupt_id: str | None = Field(default=None, exclude=True)
    # Resume a cancelled escalation as verification only: rebase + gates,
    # without returning to code or resetting gate_failures.
    resume_verify: bool = Field(default=False, exclude=True)


class Event(BaseModel):
    id: int
    run_id: str
    seq: int
    type: str
    level: str = "info"
    message: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class SystemEvent(BaseModel):
    """A process-level diagnostic record (boot, reconcile, stale recovery).

    Kept separate from `Event`: those belong to a run and feed its SSE stream;
    these explain what the backend process itself did, even when no run exists.
    """

    id: int
    created_at: datetime
    kind: str
    level: str = "info"
    source: str | None = None
    message: str | None = None
    run_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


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


class CheckSpec(BaseModel):
    """One static check the gate container runs against the workspace.

    `precommit` checks gate every commit (fast feedback while the agent fixes
    findings); `prepush` checks gate the push/PR and run once per run at the
    end, so heavyweight suites do not slow every fix round.
    """

    name: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")
    command: str = Field(min_length=1, max_length=2000)
    stage: Literal["precommit", "prepush"] = "precommit"

class RepoCheck(CheckSpec):
    """A static check configured for a specific repository."""
    source: Literal["manual", "discovered"] = "manual"


class RepoChecksUpdate(BaseModel):
    checks: list[RepoCheck] = Field(default_factory=list)
    # Shell command run in the gate container before each check, e.g. to
    # install dependencies. Empty means the checks run against the bare
    # workspace. Kept per repository because toolchains differ by project.
    setup_command: str = Field(default="", max_length=4000)


class RepoChecksConfig(RepoChecksUpdate):
    """The complete saved checks configuration for one repository."""


class AgentModelInfo(BaseModel):
    """The model one agent runs: the effective choice and its source."""

    current: str
    default: str
    available: list[str] = Field(default_factory=list)


class ModelPreflight(BaseModel):
    """One tiny completion that proves a model can actually serve a run.

    The cockpit preflights before saving a model switch so entitlement and
    quota failures (for example a Go-excluded model or an exhausted free
    allowance) surface as a clear message instead of a failed run.
    """

    model: str
    ok: bool
    reason: Literal[
        "ok",
        "not_included",
        "rate_limited",
        "unauthorized",
        "not_found",
        "unreachable",
        "error",
    ]
    message: str


class AgentPublic(BaseModel):
    """One agent the factory runs, with its skill and model choice."""

    name: str
    skill: str
    model: AgentModelInfo


class AgentModelUpdate(BaseModel):
    model: str = Field(min_length=1, max_length=200)


class RuntimeOption(BaseModel):
    """One agent runtime the cockpit can offer.

    ``available`` is false for providers the factory models but cannot run
    yet; ``connected`` reflects whether its credential is configured.
    """

    name: str
    label: str
    description: str
    available: bool = True
    connected: bool = False


class FactoryReadiness(BaseModel):
    """Whether the factory can accept work.

    A factory boots disconnected: it has no repository and no agent runtime,
    so every function that creates or advances work stays blocked until the
    cockpit connects both. The missing entries are stable ids the cockpit turns
    into guidance.
    """

    ready: bool
    missing: list[str] = Field(default_factory=list)
    agent_runtime: str = "opencode"
    runtime_connected: bool = False
    repo_connected: bool = False


class SetupRuntimeUpdate(BaseModel):
    provider: str = "opencode"
    api_key: str = Field(min_length=1, max_length=4096)


class ConnectorOption(BaseModel):
    """One model connector preset the cockpit can switch to.

    Selecting a connector applies its preset (endpoint and default coder
    model); the active one is named by ``PublicConfig.model_connector``.
    """

    name: str
    description: str


class SetupConnectorUpdate(BaseModel):
    connector: str = Field(min_length=1, max_length=64)


class SetupRepositoryUpdate(BaseModel):
    connector: str = "github"
    repo: str = Field(min_length=1, max_length=200)
    branch: str | None = Field(default=None, max_length=200)
    token: str | None = Field(default=None, max_length=4096)


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str
    agent: str = "opencode"
    agent_runtime: str = "opencode"
    model: str
    model_connector: str


class SystemVersion(BaseModel):
    """The running factory version and the latest published release."""

    current: str
    latest: str | None = None
    update_available: bool = False
    release_url: str | None = None


class SystemUpgrade(BaseModel):
    """A stack upgrade that has been kicked off from the cockpit."""

    status: str = "upgrading"
    target: str | None = None


class SystemUpgradeRequest(BaseModel):
    """Optional knobs for a cockpit-triggered upgrade."""

    # Re-apply the latest release even when it is not strictly newer — the
    # repair path when a previous swap was interrupted halfway.
    force: bool = False


class PublicConfig(BaseModel):
    agent: str = "opencode"
    agent_runtime: str = "opencode"
    version: str = "0.0.0"
    model: str
    sandbox_enabled: bool
    model_connector: str
    model_requires_key: bool = True
    repo_connector: str = "github"
    repo_default: str | None = None
    github_configured: bool = False
    pr_review: bool = False
    virtual_keys: bool = False
    static_check_command: str = ""
    checks_auto: bool = False
    escalation_threshold: int = 3
    checks_attempts: int = 1
    ready: bool = False
    missing: list[str] = Field(default_factory=list)
    runtime_connected: bool = False
    repo_connected: bool = False
    # Every agent the factory runs, keyed by name: the roster behind
    # `/api/agents`, so a cockpit can list and route to them without the
    # heavier skill/model payload.
    agents: list[str] = Field(default_factory=list)
    runtimes: list[RuntimeOption] = Field(default_factory=list)
    model_connectors: list[ConnectorOption] = Field(default_factory=list)
