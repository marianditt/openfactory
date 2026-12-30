"""Domain models and enums shared by the API, store, and worker."""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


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
    """Every way a run can park itself on a human decision or question.

    Decision kinds are answered with one of the exact `choices` their
    payload carries — the respond API refuses anything else — while the
    question kinds are answered in free text that the asking agent's own
    session consumes. Escalation (`Continue`/`Cancel`) and the plan
    workflow's confirm (`File the issues`/`Keep refining`) are distinct
    kinds, never one overloaded `graph_decision`.
    """

    # The plan workflow's single-agent interview questions and revision
    # feedback; the answer returns to the planner's session.
    AGENT_QUESTION = "agent_question"
    # A role-tagged clarification in the implement workflow: the payload
    # names which agent asked (`agent`) and where its answer returns
    # (`return_to`) — the asking role's own node.
    CLARIFY = "clarify"
    # No connected AI account can run the next round: every model is out of
    # allowance, or the sign-in ended. Continue repeats the round.
    BLOCKED = "blocked"
    # The implement workflow's Continue-or-Cancel decision once the shared
    # attempt bound is reached; the payload carries the failing loop's
    # `origin`.
    ESCALATION = "escalation"
    # The plan workflow's file-or-refine decision over the proposed plan.
    PLAN_CONFIRM = "plan_confirm"
    # The human's review of the pull request the implement workflow opened.
    PR_REVIEW = "pr_review"


class InterruptStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    CANCELLED = "cancelled"


# Choices offered by the implement workflow's `escalation` interrupt when an
# automatic failure loop — a QA gate, the implementation reviewer, recurring rebase
# conflicts, or a relay that never commits — reaches the `OPENFACTORY_ATTEMPTS`
# bound. The human answers with
# one of these exact strings; the cockpit renders them as buttons and the
# respond API refuses anything else. They live here — not in the graph module
# — because the store also reads them: an answered escalation interrupt with
# the `Cancel` answer is what makes a cancelled run eligible to resume as
# verification (rebase and re-run the gates without another fix round).
GATE_CONTINUE = "Continue"
GATE_CANCEL = "Cancel"
GATE_CHOICES = [GATE_CONTINUE, GATE_CANCEL]
# Which listed choice performs a destructive action. The cockpit styles
# exactly these as danger buttons — it never guesses from the label text.
GATE_DESTRUCTIVE = [GATE_CANCEL]
# The escalation of checks that cannot start offers this instead of Continue.
GATE_RETRY = "Try again"


class EscalationOrigin(StrEnum):
    """What the human is asked to decide about.

    The implement workflow's escalation interrupt carries one of these as
    `origin` — a gate's stage label, the implementation reviewer whose rejections piled
    up, the rebase whose conflicts kept recurring, or the relay that kept
    delegating without ever committing — beside that loop's failure
    feedback, so the cockpit can say what the human is deciding about. The
    field is deliberately nothing like a clarify's `agent` / `return_to`
    routing: an escalation parks the whole run on one Continue-or-Cancel
    decision, never one role's session.
    """

    CHECKS = "checks"
    TESTS = "tests"
    QUALITY = "quality"
    # Docker cannot run the checks: nothing in the project is at fault, so
    # the first failure escalates at once, with nothing counted.
    UNAVAILABLE = "unavailable"
    IMPLEMENTATION_REVIEWER = "implementation_reviewer"
    PLAN_REVIEWER = "plan_reviewer"
    CONFLICTS = "conflicts"
    # The relay's own bound: more calls to one delegate than the
    # per-role round bound (the same `OPENFACTORY_ATTEMPTS` threshold)
    # without a commit decision.
    DELEGATES = "delegates"
    # The orchestrator chose commit while a rebase conflict was still
    # unresolved. Committing past a conflict is never executed: the first
    # such violation escalates at once, with nothing counted.
    CONFLICT_IGNORED = "conflict_ignored"
    # A delegate's real file changes crossed its role view: test content
    # from the implementer or source content from the tester. The changes
    # are never accepted: the first violation escalates at once, with
    # nothing counted.
    VIEW_VIOLATION = "view_violation"
    # A role could not produce a decision that satisfies its closed option
    # set even after one in-session correction. No degraded decision is
    # ever substituted and the run never fails: the human decides.
    PROTOCOL_BREACH = "protocol_breach"


class ProtocolBreach(BaseModel):
    """One role's unusable decision after its in-session correction round.

    The factory never guesses a decision from a malformed line and never
    fails the run over one: this small record carries the role's contract
    violation into the escalation, where the human decides what to do.
    """

    role: str
    detail: str


class ViewViolation(BaseModel):
    """One delegate's derived changes outside its role view.

    The graph derives the changes from the workspace diff — the agent never
    reports them — and carries this small record into the escalation, where
    the human judges what to do next.
    """

    role: str
    offenders: list[str]
    bounds: list[str]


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


class CommitDecision(BaseModel):
    """The orchestrator's structured commit instruction: what the run's single
    commit says, the change's version impact, and the merge request's own
    title and description.

    `role: "commit"` in a `DelegateDecision` is the relay's completion
    signal — the tester's and the implementer's work is committed as the
    run's single commit — and this is the whole payload that decision
    carries. The automation, never an agent, applies it: the commit message
    rides the git commit, the title and description ride the pull request,
    and the version impact is recorded in the event stream and the PR body
    (the factory never bumps version files itself).
    """

    message: str = Field(min_length=1, max_length=20_000)
    version: Literal["patch", "minor", "major"]
    mr_title: str = Field(min_length=1, max_length=256)
    mr_description: str = Field(min_length=1, max_length=20_000)

    @field_validator("message", "mr_title", "mr_description")
    @classmethod
    def field_must_have_content(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("commit decision field must not be blank")
        return stripped


class DelegateDecision(BaseModel):
    """The orchestrator's structured result: one routing and its payload.

    The orchestrator routes and relays only: `role` is what happens next —
    a delegate round for the `tester` or the `implementer`, or `commit` to
    commit both delegates' work as the run's single commit. A delegate
    round carries the complete `brief` that role receives; a commit
    decision carries the structured `CommitDecision` the automation
    applies. The orchestrator node validates the whole decision at once —
    a missing role, an unknown role, a blank brief, a commit decision
    without its payload, or a commit chosen while a rebase conflict is
    unresolved fails the run loudly rather than routing without content.
    """

    role: Literal["tester", "implementer", "commit"]
    brief: str | None = Field(default=None, max_length=20_000)
    commit: CommitDecision | None = None

    @field_validator("brief")
    @classmethod
    def brief_must_have_content(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("brief must not be blank")
        return stripped

    @model_validator(mode="after")
    def payload_matches_role(self) -> DelegateDecision:
        if self.role == "commit":
            if self.commit is None:
                raise ValueError("a commit decision requires its commit payload")
            if self.brief is not None:
                raise ValueError("a commit decision carries commit, not a brief")
        else:
            if not self.brief:
                raise ValueError("a delegate decision requires a non-empty brief")
            if self.commit is not None:
                raise ValueError("a delegate decision carries a brief, not commit")
        return self


class PlanReviewFeedback(BaseModel):
    """The plan reviewer's rejection: what the planner has to change."""

    planner: str = Field(min_length=1, max_length=20_000)

    @field_validator("planner")
    @classmethod
    def section_must_have_content(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("feedback section must not be blank")
        return stripped


class ImplementationReviewFeedback(BaseModel):
    """The implementation reviewer's structured rejection: one section per delegate role.

    Both sections are mandatory non-empty strings; the explicit word `none`
    is how a role with nothing to address says so. An all-`none` rejection
    fails the run loudly — a rejection that names nothing to change is a
    loop without content.
    """

    tester: str = Field(min_length=1, max_length=20_000)
    implementer: str = Field(min_length=1, max_length=20_000)

    @field_validator("tester", "implementer")
    @classmethod
    def section_must_have_content(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("feedback section must not be blank")
        return stripped

    @model_validator(mode="after")
    def at_least_one_actionable(self) -> ImplementationReviewFeedback:
        if self.tester.lower() == "none" and self.implementer.lower() == "none":
            raise ValueError("at least one feedback section must be actionable")
        return self

    def render(self) -> str:
        """The plain-text sections sent to the orchestrator."""
        return f"tester: {self.tester}\n\nimplementer: {self.implementer}"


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
    # Findings the human's exceptions covered in the latest quality round.
    excepted_findings: int = 0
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
    # without returning to code or resetting the attempt count.
    resume_verify: bool = Field(default=False, exclude=True)
    # The run yielded at a step boundary and continues from its checkpoint.
    continue_checkpoint: bool = Field(default=False, exclude=True)
    # Scheduling (ADR 0042): time spent executing, and the run's place in turn.
    computing_seconds: float = Field(default=0.0, exclude=True)
    scheduling_time: float = Field(default=0.0, exclude=True)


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
    # The optional note the human attached to an escalation decision. It is
    # delivered to the orchestrator's next round when the choice is
    # Continue — the human's guidance for how the relay should proceed —
    # and recorded (unused) on Cancel. No other interrupt kind carries one.
    prompt: str | None = None
    created_at: datetime
    answered_at: datetime | None = None


# Why a human excepts a finding; blank is no reason.
ExceptionReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]

# The fields that say what each scope of quality exception covers.
_EXCEPTION_TARGETS = {
    "finding": ("rule", "file", "fingerprint"),
    "rule": ("rule", "path"),
    "path": ("path",),
}


class FindingRef(BaseModel):
    """One quality finding, as an exception of scope `finding` names it."""

    rule: str = Field(min_length=1, max_length=200)
    file: str = Field(min_length=1, max_length=4000)
    fingerprint: str = Field(min_length=1, max_length=200)


class QualityExceptionCreate(BaseModel):
    """A human's permanent or temporary exception from the quality gate."""

    scope: Literal["finding", "rule", "path"]
    reason: ExceptionReason
    # The last day the exception applies; None never expires.
    expires_on: date | None = None
    rule: str | None = Field(default=None, max_length=200)
    file: str | None = Field(default=None, max_length=4000)
    fingerprint: str | None = Field(default=None, max_length=200)
    path: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def target_matches_scope(self) -> QualityExceptionCreate:
        targets = _EXCEPTION_TARGETS[self.scope]
        missing = [name for name in targets if not (getattr(self, name) or "").strip()]
        if missing:
            raise ValueError(f"scope {self.scope!r} requires {', '.join(missing)}")
        for name in {"rule", "file", "fingerprint", "path"} - set(targets):
            setattr(self, name, None)
        return self


class QualityException(QualityExceptionCreate):
    """A stored quality exception of one repository."""

    id: str
    created_at: datetime


class QualityGrant(BaseModel):
    """The findings a human excepts while answering a quality escalation."""

    findings: list[FindingRef] = Field(min_length=1)
    reason: ExceptionReason
    expires_on: date | None = None


class InterruptResponse(BaseModel):
    """One answer to an interrupt.

    `response` is the answer itself: free text for the question kinds, one
    of the listed choices for the decision kinds. `prompt` is the optional
    note an escalation may carry beside its choice — accepted only for
    `escalation` interrupts, delivered to the orchestrator on Continue.
    """

    response: str = Field(min_length=1, max_length=20_000)
    prompt: str | None = Field(default=None, max_length=20_000)
    # Only for a quality escalation answered with Continue.
    exceptions: QualityGrant | None = None


class DiffResponse(BaseModel):
    diff: str
    files: list[str] = Field(default_factory=list)


class GateStep(BaseModel):
    """How one step of a gate round ended, and the file that holds its output."""

    name: str
    command: str = ""
    passed: bool
    exit_code: int | None = None
    seconds: float | None = None
    # The quality gate's steps count what they found.
    findings: int = 0
    output: str = ""
    lines: int = 0


class GateRound(BaseModel):
    """One round of the checks, quality, or tests gate."""

    id: str
    gate: str
    passed: bool
    # The gate could not judge the change, so nothing in it has failed.
    unavailable: bool = False
    finished_at: datetime
    steps: list[GateStep]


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


class ModelChoice(BaseModel):
    """One model an agent can run, on one connected AI account."""

    model_config = ConfigDict(frozen=True)

    account: str = Field(min_length=1, max_length=64)
    model: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][\w./:@\[\]-]*$")


# How much the agents may cost; None is the user's own choice of models.
Quality = Literal["economical", "balanced", "best"]


class AgentPublic(BaseModel):
    """One agent the factory runs: what it does, and the models it uses."""

    name: str
    description: str
    skill: str
    # In the order they are tried.
    models: list[ModelChoice]


class AgentModelsUpdate(BaseModel):
    models: list[ModelChoice] = Field(min_length=1, max_length=10)


class QualityUpdate(BaseModel):
    quality: Quality


class UsageWindow(BaseModel):
    """How much of one allowance window an account has used, from 0 to 1."""

    name: str
    used: float
    resets_at: datetime | None = None


class LimitedModel(BaseModel):
    model: str
    until: datetime


class AccountPublic(BaseModel):
    """One AI account the user can connect."""

    name: str
    label: str
    description: str
    login_methods: list[str]
    connected: bool
    usage: list[UsageWindow] = Field(default_factory=list)
    limited: list[LimitedModel] = Field(default_factory=list)


class AccountModel(BaseModel):
    """One model an account offers, with a warning the user should see."""

    id: str
    note: str = ""


class FactoryReadiness(BaseModel):
    """Whether the factory can accept work.

    A factory boots disconnected: it has no repository and no AI account,
    so every function that creates or advances work stays blocked until the
    cockpit connects both. The missing entries are stable ids the cockpit turns
    into guidance.
    """

    ready: bool
    missing: list[str] = Field(default_factory=list)
    account_connected: bool = False
    repo_connected: bool = False


class SetupRepositoryUpdate(BaseModel):
    connector: str = "github"
    repo: str = Field(min_length=1, max_length=200)
    branch: str | None = Field(default=None, max_length=200)
    token: str | None = Field(default=None, max_length=4096)


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str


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
    version: str = "0.0.0"
    repo_connector: str = "github"
    repo_default: str | None = None
    github_configured: bool = False
    pr_review: bool = False
    # Bound on automatic failure/retry loops; a clarify never counts.
    attempts: int = 3
    ready: bool = False
    missing: list[str] = Field(default_factory=list)
    account_connected: bool = False
    repo_connected: bool = False
    # Every agent the factory runs, keyed by name: the roster behind
    # `/api/agents`, so a cockpit can list and route to them without the
    # heavier skill/model payload.
    agents: list[str] = Field(default_factory=list)
    # The chosen quality level; None when the user chose the models.
    quality: Quality | None = None
