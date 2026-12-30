"""HTTP API: runs, SSE, interrupts, diff, health."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, status
from fastapi.responses import PlainTextResponse, StreamingResponse
from starlette.requests import HTTPConnection

from .. import __version__, terminal
from ..accounts import AccountError, Accounts
from ..agents.base import AgentRole
from ..agents.skills import AGENT_DESCRIPTIONS, AGENT_SKILLS
from ..automation.graph import PR_REVIEW_CHOICES, PR_REVIEW_REJECT
from ..automation.plan import PLAN_CHOICES
from ..checks import COMMAND_FILES, discover_checks
from ..config import settings_for
from ..connectors.github import issue_number
from ..connectors.repos import GitError, get_repo_provider
from ..diagnostics import record
from ..gate_reports import list_rounds, read_output
from ..harnesses import HARNESSES
from ..models import (
    GATE_CHOICES,
    GATE_CONTINUE,
    TERMINAL_STATUSES,
    AccountModel,
    AccountPublic,
    AgentModelsUpdate,
    AgentPublic,
    DiffResponse,
    Event,
    FactoryReadiness,
    GateRound,
    HealthResponse,
    Interrupt,
    InterruptKind,
    InterruptResponse,
    InterruptStatus,
    IssuePublic,
    LimitedModel,
    PublicConfig,
    QualityException,
    QualityExceptionCreate,
    QualityUpdate,
    RepoCheck,
    RepoChecksConfig,
    RepoChecksUpdate,
    Run,
    RunCreate,
    RunStatus,
    RunWorkflow,
    SetupRepositoryUpdate,
    SystemEvent,
    SystemUpgrade,
    SystemUpgradeRequest,
    SystemVersion,
)
from ..quality_exceptions import check_glob
from ..setup import (
    SetupError,
    connect_repository,
    disconnect_repository,
    factory_readiness,
)
from ..system import UpgradeError, start_upgrade, version_status


async def refuse_other_websites(connection: HTTPConnection) -> None:
    """Keep a page the user visits elsewhere from driving their factory.

    Browsers name the asking page on every request that could change
    something. The cockpit is served from the API's own host; the CLI is no
    browser and names nothing.
    """
    if "origin" in connection.headers and not terminal.same_origin(connection):
        raise HTTPException(status_code=403, detail="Requests from other websites are refused.")


router = APIRouter(dependencies=[Depends(refuse_other_websites)], prefix="/api")


def _state(request: Request):
    return request.app.state


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(status="ok", version=__version__)


@router.get("/system/version", response_model=SystemVersion)
async def system_version(request: Request) -> SystemVersion:
    """The running version and the latest published release, best effort."""
    return await version_status(await settings_for(request))


@router.get("/system/diagnostics", response_model=list[SystemEvent])
async def system_diagnostics(
    request: Request,
    kind: str | None = None,
    after_id: int = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[SystemEvent]:
    """Recent process-level diagnostics (boots, reconcile, stale recovery).

    Read-only and best effort: an app without a store simply reports no records.
    """
    store = getattr(_state(request), "store", None)
    if store is None:
        return []
    return await store.list_system_events(kind=kind, after_id=after_id, limit=limit)


@router.post("/system/upgrade", response_model=SystemUpgrade)
async def system_upgrade(payload: SystemUpgradeRequest, request: Request) -> SystemUpgrade:
    """Pull the latest release and recreate the running stack.

    The response is sent before the swap: the helper container that performs
    it replaces the backend serving this request. The cockpit polls
    ``/api/health`` until the new version answers.
    """
    _state(request)
    try:
        return await start_upgrade(await settings_for(request), force=payload.force)
    except UpgradeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


# ── AI accounts ─────────────────────────────────────────────────────────────


def _accounts(request: Request) -> Accounts:
    return _state(request).accounts


def _harness_name(name: str) -> str:
    if name not in HARNESSES:
        raise HTTPException(status_code=404, detail=f"unknown AI account {name!r}")
    return name


@router.get("/accounts", response_model=list[AccountPublic])
async def list_accounts(request: Request) -> list[AccountPublic]:
    """Every AI account the user can connect, and how much of it is used."""
    store = _state(request).store
    logins = await store.get_logins()
    limits = await store.get_limits()
    return [
        AccountPublic(
            name=harness.name,
            label=harness.label,
            description=harness.description,
            login_methods=list(harness.login_methods),
            connected=harness.name in logins,
            usage=await store.get_usage(harness.name),
            limited=[
                LimitedModel(model=choice.model, until=until)
                for choice, until in limits.items()
                if choice.account == harness.name
            ],
        )
        for harness in HARNESSES.values()
    ]


@router.websocket("/accounts/{name}/login")
async def login(name: str, method: str, websocket: WebSocket) -> None:
    """The provider's own sign-in, in a terminal; see `terminal`."""
    await terminal.login(websocket, websocket.app.state.accounts, name, method)


@router.delete("/accounts/{name}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_account(name: str, request: Request) -> None:
    """Sign out and delete everything the account stored."""
    try:
        await _accounts(request).disconnect(_harness_name(name))
    except AccountError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/accounts/{name}/models", response_model=list[AccountModel])
async def account_models(name: str, request: Request) -> list[AccountModel]:
    try:
        models = await _accounts(request).models(_harness_name(name))
    except AccountError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return [AccountModel(id=model.id, note=model.note) for model in models]


# ── agents ──────────────────────────────────────────────────────────────────


async def _agent_public(role: AgentRole, request: Request) -> AgentPublic:
    return AgentPublic(
        name=role,
        description=AGENT_DESCRIPTIONS[role],
        skill=AGENT_SKILLS[role],
        models=await _state(request).store.get_agent_models(role),
    )


@router.get("/agents", response_model=list[AgentPublic])
async def list_agents(request: Request) -> list[AgentPublic]:
    """Every agent the factory runs, and the models it uses in order."""
    return [await _agent_public(role, request) for role in AGENT_SKILLS]


@router.put("/agents/{name}/models", response_model=AgentPublic)
async def set_agent_models(
    name: str, payload: AgentModelsUpdate, request: Request
) -> AgentPublic:
    """Choose one agent's models; each new one has to answer first."""
    if name not in AGENT_SKILLS:
        raise HTTPException(status_code=404, detail=f"unknown agent {name!r}")
    for choice in payload.models:
        _harness_name(choice.account)
    if len(set(payload.models)) != len(payload.models):
        raise HTTPException(status_code=422, detail="Each model can be in the list only once.")
    try:
        await _accounts(request).set_models(AgentRole(name), payload.models)
    except AccountError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await _agent_public(AgentRole(name), request)


@router.put("/quality", response_model=list[AgentPublic])
async def set_quality(payload: QualityUpdate, request: Request) -> list[AgentPublic]:
    """Choose every agent's models at once, by quality level."""
    try:
        await _accounts(request).set_quality(payload.quality)
    except AccountError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await list_agents(request)


@router.get("/config", response_model=PublicConfig)
async def config(request: Request) -> PublicConfig:
    settings = await settings_for(request)
    readiness = await factory_readiness(settings, _state(request).store)
    return PublicConfig(
        version=__version__,
        repo_connector=settings.repo_connector,
        repo_default=settings.repo_default,
        github_configured=bool(settings.github_token),
        pr_review=settings.pr_review,
        attempts=settings.attempts,
        ready=readiness.ready,
        missing=readiness.missing,
        account_connected=readiness.account_connected,
        repo_connected=readiness.repo_connected,
        agents=list(AGENT_SKILLS),
        quality=await _accounts(request).quality(),
    )


@router.put("/setup/repository", response_model=FactoryReadiness)
async def setup_repository(
    payload: SetupRepositoryUpdate, request: Request
) -> FactoryReadiness:
    """Connect or replace the default repository (write-only token)."""
    state = _state(request)
    store = getattr(state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="the store is not available")
    try:
        return await connect_repository(await settings_for(request), store, payload)
    except SetupError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/setup/repository", response_model=FactoryReadiness)
async def remove_repository(request: Request) -> FactoryReadiness:
    state = _state(request)
    store = getattr(state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="the store is not available")
    return await disconnect_repository(await settings_for(request), store)


async def _require_activated(request: Request) -> None:
    settings = await settings_for(request)
    readiness = await factory_readiness(settings, _state(request).store)
    if not settings.testing and not readiness.ready:
        raise HTTPException(
            status_code=409,
            detail=(
                "The factory is not activated yet. Connect "
                + " and ".join(
                    "an AI account" if item == "ai_account" else "a repository"
                    for item in readiness.missing
                )
                + " in the cockpit setup."
            ),
        )


@router.get("/issues", response_model=list[IssuePublic])
async def list_issues(request: Request, repo: str | None = None) -> list[IssuePublic]:
    """The connected repository's open issues, for the dispatch picker.

    The picker needs numbers and titles only: a selected issue's *content* is
    pulled by the workflow when its run starts — with the backend-owned
    token, so the text reaches the agent through the backend alone — and
    never travels with this listing. Read-only; an unreachable GitHub
    surfaces as `502`, a provider without issues as `409`.
    """
    _state(request)
    await _require_activated(request)
    repo_ref = await _repo_ref(request, repo)
    provider = get_repo_provider(await settings_for(request), repo_ref)
    if not getattr(provider, "supports_issue_listing", False):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The connected repository provider has no issues to list.",
        )
    try:
        issues = await provider.list_open_issues(repo_ref)
    except GitError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return [
        IssuePublic(
            number=issue.number, title=issue.title, url=issue.url, labels=issue.labels
        )
        for issue in issues
    ]


@router.post("/runs", response_model=Run, status_code=status.HTTP_201_CREATED)
async def create_run(payload: RunCreate, request: Request) -> Run:
    state = _state(request)
    settings = await settings_for(request)
    await _require_activated(request)
    if payload.issue is not None:
        # Selecting an issue is an implement-workflow entry point; the plan
        # workflow's input is the idea itself.
        if payload.workflow == RunWorkflow.PLAN:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    "Selecting an issue is an implement-workflow entry point; "
                    "describe the idea as the task instead."
                ),
            )
        if issue_number(payload.issue) is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The issue must reference an issue number, like '#123' or an issue URL.",
            )
    if payload.repo is None and settings.repo_default:
        payload = payload.model_copy(update={"repo": settings.repo_default})
    run = await state.store.create_run(payload)
    await state.recorder.emit(
        run.id,
        "run.created",
        message=run.task,
        data={"run": run.model_dump(mode="json")},
    )
    state.worker.wake()
    return run


@router.post("/runs/{run_id}/retry", response_model=Run, status_code=status.HTTP_201_CREATED)
async def retry_run(run_id: str, request: Request) -> Run:
    """Start a fresh run from a finished run's task and configuration.

    This creates a new run rather than resuming the old one: a run interrupted
    mid-execution may already have committed, pushed, or opened a PR, and those
    side effects cannot be replayed safely. The source run is left untouched.
    """
    state = _state(request)
    await _require_activated(request)
    source = await state.store.get_run(run_id)
    if source is None:
        raise HTTPException(status_code=404, detail="run not found")
    if source.status not in {RunStatus.FAILED, RunStatus.CANCELLED}:
        raise HTTPException(
            status_code=409,
            detail="only failed or cancelled runs can be retried",
        )
    retry = await state.store.create_run(
        RunCreate(
            task=source.task,
            repo=source.repo,
            issue=source.issue,
            workflow=source.workflow,
        )
    )
    await state.recorder.emit(
        retry.id,
        "run.created",
        message=retry.task,
        data={"run": retry.model_dump(mode="json"), "retried_from": source.id},
    )
    await record(
        state.store,
        "run.retried",
        source="api",
        message="retried a finished run",
        run_id=retry.id,
        data={"source_run_id": source.id, "source_status": source.status.value},
    )
    state.worker.wake()
    return retry


async def _resume_verification_eligible(request: Request, run: Run) -> bool:
    """A cancelled implement run the human ended at the escalation decision.

    Always a human action, never automatic: eligibility only says the run
    stopped at a gate escalation the user cancelled, so re-running the gates
    (typically after the checks or their infrastructure were fixed) can still
    publish the unchanged commit. No factory or repository state is checked —
    a resume that no longer applies fails the run with a clear error instead.
    """
    if run.status is not RunStatus.CANCELLED:
        return False
    if run.workflow != RunWorkflow.IMPLEMENT:
        return False
    return await _state(request).store.escalation_cancel_eligible(run.id)


@router.get("/runs/{run_id}/resume-verification", response_model=dict[str, bool])
async def can_resume_verification(run_id: str, request: Request) -> dict[str, bool]:
    """Whether the run can be resumed for verification (see POST below)."""
    run = await _state(request).store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return {"eligible": await _resume_verification_eligible(request, run)}


@router.post(
    "/runs/{run_id}/resume-verification",
    response_model=Run,
    status_code=status.HTTP_202_ACCEPTED,
)
async def resume_verification(run_id: str, request: Request) -> Run:
    """Resume a run cancelled at escalation by re-running the gates only.

    A manual action for the case where the checks or their infrastructure —
    not the change itself — were broken: the run rebases onto the latest base
    (picking up any fixes) and runs checks and tests again. It never returns
    to the agent and never resets the failure count, so a failing gate
    escalates again immediately; a passing one publishes as usual.
    """
    state = _state(request)
    await _require_activated(request)
    run = await state.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if not await _resume_verification_eligible(request, run):
        raise HTTPException(
            status_code=409,
            detail="run is not eligible for verification resume",
        )
    updated = await state.store.requeue_for_verification(run_id)
    if updated is None:
        raise HTTPException(status_code=404, detail="run not found")
    await state.recorder.emit(
        run_id,
        "run.status",
        message="queued for verification resume",
        data={"status": updated.status.value, "resume_verify": True},
    )
    await record(
        state.store,
        "run.resume_verification",
        source="api",
        message="resumed cancelled escalation for verification",
        run_id=run_id,
        data={"run_id": run_id},
    )
    state.worker.wake()
    return updated


@router.get("/runs", response_model=list[Run])
async def list_runs(
    request: Request,
    status_filter: Annotated[RunStatus | None, Query(alias="status")] = None,
) -> list[Run]:
    return await _state(request).store.list_runs(status_filter)


@router.get("/runs/{run_id}", response_model=Run)
async def get_run(run_id: str, request: Request) -> Run:
    run = await _state(request).store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run


@router.get("/runs/{run_id}/events.json", response_model=list[Event])
async def list_events(run_id: str, request: Request, after_id: int = 0) -> list[Event]:
    run = await _state(request).store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return await _state(request).store.list_events(run_id, after_id=after_id)


def _sse(event: Event) -> str:
    data = json.dumps(event.model_dump(mode="json"))
    return f"id: {event.id}\nevent: {event.type}\ndata: {data}\n\n"


@router.get("/runs/{run_id}/events")
async def stream_events(run_id: str, request: Request) -> StreamingResponse:
    state = _state(request)
    run = await state.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")

    last_event_id = request.headers.get("last-event-id") or request.query_params.get("after")
    try:
        last = int(last_event_id) if last_event_id else 0
    except ValueError:
        last = 0

    async def generate():
        nonlocal last
        async with state.bus.subscribe(run_id) as queue:
            for event in await state.store.list_events(run_id, after_id=last):
                last = event.id
                yield _sse(event)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=15)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                if event.id <= last:
                    continue
                last = event.id
                yield _sse(event)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/runs/{run_id}/interrupts", response_model=list[Interrupt])
async def list_run_interrupts(run_id: str, request: Request) -> list[Interrupt]:
    return await _state(request).store.list_interrupts(run_id)


@router.get("/interrupts", response_model=list[Interrupt])
async def list_interrupts(
    request: Request,
    status_filter: Annotated[
        InterruptStatus | None, Query(alias="status")
    ] = InterruptStatus.PENDING,
) -> list[Interrupt]:
    return await _state(request).store.list_interrupts(status=status_filter)


# Interrupt kinds answered with a defined choice instead of free text. The
# cockpit renders their `choices` as buttons; the API refuses any other answer
# so prose can never be matched into a merge, close, or fail action. Free
# text is reserved for the question kinds — `agent_question` and the
# role-tagged `clarify` — where the answer is consumed by the asking agent
# rather than interpreted as an action.
_DECISION_KINDS = (
    InterruptKind.PR_REVIEW,
    InterruptKind.ESCALATION,
    InterruptKind.BLOCKED,
    InterruptKind.PLAN_CONFIRM,
)


def _allowed_choices(interrupt: Interrupt) -> list[str]:
    """The exact answers a decision interrupt accepts, for error messages."""
    raw = interrupt.payload.get("choices")
    if isinstance(raw, list) and raw:
        return [str(item) for item in raw]
    # Tampered rows: fall back to the choices the graphs define for the kind.
    if interrupt.kind is InterruptKind.PR_REVIEW:
        return PR_REVIEW_CHOICES
    if interrupt.kind in (InterruptKind.ESCALATION, InterruptKind.BLOCKED):
        return GATE_CHOICES
    return PLAN_CHOICES


def _check_choice(interrupt: Interrupt, response: str) -> None:
    """Refuse free text where a pending decision takes only its choices."""
    if interrupt.status is not InterruptStatus.PENDING or interrupt.kind not in _DECISION_KINDS:
        return
    allowed = _allowed_choices(interrupt)
    if response in allowed:
        return
    choices = ", ".join(f"'{choice}'" for choice in allowed)
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail=(
            "This decision accepts only its defined choices "
            f"({choices}). Free text answers are only for agent questions."
        ),
    )


def _escalation_note(interrupt: Interrupt, payload: InterruptResponse) -> str | None:
    """The optional note, which is the escalation's alone.

    It is delivered to the orchestrator's next round when the choice is
    Continue. No other decision kind accepts one — its answer must stay a pure
    action.
    """
    prompt = (payload.prompt or "").strip() or None
    if prompt is not None and interrupt.kind is not InterruptKind.ESCALATION:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only an escalation decision carries an optional note for the orchestrator.",
        )
    return prompt


def _check_grant(interrupt: Interrupt, payload: InterruptResponse) -> None:
    """A `ValueError` unless this answer may grant exactly these exceptions."""
    if interrupt.kind is not InterruptKind.ESCALATION or payload.response != GATE_CONTINUE:
        raise ValueError("exceptions are granted by continuing a quality escalation")
    if (payload.prompt or "").strip():
        raise ValueError("a grant takes no note: no agent round follows it")
    offered = {
        (item["rule"], item["file"], item["fingerprint"])
        for item in interrupt.payload.get("findings") or []
    }
    selected = payload.exceptions.findings
    if any((item.rule, item.file, item.fingerprint) not in offered for item in selected):
        raise ValueError("only findings of this escalation can be excepted")


async def _grant_exceptions(
    store, interrupt: Interrupt, payload: InterruptResponse
) -> Interrupt | None:
    _check_grant(interrupt, payload)
    grant = payload.exceptions
    run = await store.get_run(interrupt.run_id)
    items = [
        QualityExceptionCreate(
            scope="finding",
            reason=grant.reason,
            expires_on=grant.expires_on,
            **finding.model_dump(),
        )
        for finding in grant.findings
    ]
    return await store.grant_quality_exceptions(
        interrupt.run_id, interrupt.id, run.repo or "", items
    )


@router.post(
    "/runs/{run_id}/interrupts/{interrupt_id}/respond", response_model=Interrupt
)
async def respond(
    run_id: str, interrupt_id: str, payload: InterruptResponse, request: Request
) -> Interrupt:
    state = _state(request)
    interrupt = await state.store.get_interrupt(interrupt_id)
    if interrupt is None or interrupt.run_id != run_id:
        raise HTTPException(status_code=404, detail="interrupt not found")
    _check_choice(interrupt, payload.response)
    prompt = _escalation_note(interrupt, payload)
    try:
        if payload.exceptions is None:
            answered = await state.store.answer_interrupt(
                run_id, interrupt_id, payload.response, prompt=prompt
            )
        else:
            answered = await _grant_exceptions(state.store, interrupt, payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if answered is None:
        raise HTTPException(status_code=404, detail="interrupt not found")
    await state.recorder.emit(
        run_id,
        "interrupt.answered",
        message=payload.response,
        data={"interrupt_id": interrupt_id, "response": payload.response},
    )
    state.worker.wake()
    return answered


@router.get("/runs/{run_id}/diff", response_model=DiffResponse)
async def get_diff(run_id: str, request: Request) -> DiffResponse:
    state = _state(request)
    run = await state.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    workspace = (await settings_for(request)).workspaces_dir / run_id
    if not workspace.is_dir():
        return DiffResponse(diff="", files=[])
    provider = get_repo_provider(await settings_for(request), run.repo)
    try:
        diff, files = await provider.diff(workspace, run.base_sha)
    except GitError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return DiffResponse(diff=diff, files=files)


async def _run_workspace(run_id: str, request: Request) -> Path:
    if await _state(request).store.get_run(run_id) is None:
        raise HTTPException(status_code=404, detail="run not found")
    return (await settings_for(request)).workspaces_dir / run_id


@router.get("/runs/{run_id}/reports", response_model=list[GateRound])
async def get_reports(run_id: str, request: Request) -> list[GateRound]:
    """Every gate round of the run, oldest first."""
    return list_rounds(await _run_workspace(run_id, request))


@router.get("/runs/{run_id}/reports/{round_id}/{output}", response_class=PlainTextResponse)
async def get_report_output(
    run_id: str, round_id: str, output: str, request: Request
) -> PlainTextResponse:
    """The complete output of one step of a gate round."""
    workspace = await _run_workspace(run_id, request)
    # Looked up among the recorded ones, so no name can lead anywhere else.
    for gate_round in list_rounds(workspace):
        for step in gate_round.steps:
            if (gate_round.id, step.output) == (round_id, output):
                return PlainTextResponse(
                    read_output(workspace, gate_round, step),
                    headers={
                        "Content-Disposition": f'attachment; filename="{round_id}-{output}"'
                    },
                )
    raise HTTPException(status_code=404, detail="report not found")


@router.post("/runs/{run_id}/pull-request/sync", response_model=Run)
async def sync_pull_request(run_id: str, request: Request) -> Run:
    """Refresh the stored PR state from the repository provider."""
    state = _state(request)
    run = await _run_with_pull_request(run_id, request)
    provider = await _pull_request_provider(request, run)
    try:
        pr = await provider.sync_pull_request(run.repo, run.pr_number)
    except GitError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    updated = await state.store.update_run(
        run_id,
        pr_state=pr.state,
        merged_sha=pr.merge_commit_sha or run.merged_sha,
    )
    await state.recorder.emit(
        run_id,
        "run.pr",
        message=f"PR #{pr.number} is {pr.state}",
        data={"pr_url": pr.url, "pr_number": pr.number, "pr_state": pr.state},
    )
    return updated or run


@router.post("/runs/{run_id}/pull-request/close", response_model=Run)
async def close_pull_request(run_id: str, request: Request) -> Run:
    """Reject a run's pull request by closing it without merging.

    While the PR review is still pending, rejection *is* the review decision:
    the pending `pr_review` interrupt is answered so the graph itself closes
    the PR on resume. Otherwise the PR is closed directly — for a run that
    ended with the PR left open.
    """
    state = _state(request)
    run = await _run_with_pull_request(run_id, request)
    if run.pr_state == "merged":
        raise HTTPException(
            status_code=409, detail=f"PR #{run.pr_number} is already merged"
        )
    review = await _pending_pr_review(state.store, run)
    if review is not None:
        return await _reject_review(state, run, review)
    return await _close_directly(request, run)


async def _run_with_pull_request(run_id: str, request: Request) -> Run:
    run = await _state(request).store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if not run.pr_number:
        raise HTTPException(status_code=409, detail="this run has no pull request")
    return run


async def _pull_request_provider(request: Request, run: Run):
    provider = get_repo_provider(await settings_for(request), run.repo)
    if not provider.supports_pull_requests:
        raise HTTPException(status_code=409, detail="the repository provider has no pull requests")
    return provider


async def _pending_pr_review(store, run: Run) -> Interrupt | None:
    if not run.awaiting_interrupt_id:
        return None
    interrupt = await store.get_interrupt(run.awaiting_interrupt_id)
    if interrupt is None or interrupt.status is not InterruptStatus.PENDING:
        return None
    return interrupt if interrupt.kind is InterruptKind.PR_REVIEW else None


async def _reject_review(state, run: Run, review: Interrupt) -> Run:
    """Answer the pending review, so the graph closes the PR on resume."""
    try:
        await state.store.answer_interrupt(run.id, review.id, PR_REVIEW_REJECT)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await state.recorder.emit(
        run.id,
        "interrupt.answered",
        message=PR_REVIEW_REJECT,
        data={"interrupt_id": review.id, "response": PR_REVIEW_REJECT},
    )
    state.worker.wake()
    return await state.store.get_run(run.id) or run


async def _close_directly(request: Request, run: Run) -> Run:
    state = _state(request)
    provider = await _pull_request_provider(request, run)
    try:
        pr = await provider.close_pull_request(run.repo, run.pr_number)
    except GitError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    updated = await state.store.update_run(run.id, pr_state=pr.state or "closed")
    await state.recorder.emit(
        run.id,
        "run.pr",
        message=f"PR #{run.pr_number} rejected and closed",
        data={
            "pr_url": pr.url or run.pr_url,
            "pr_number": run.pr_number,
            "pr_state": pr.state or "closed",
        },
    )
    return updated or run


@router.post("/runs/{run_id}/cancel", response_model=Run, status_code=status.HTTP_202_ACCEPTED)
async def cancel(run_id: str, request: Request) -> Run:
    """Stop a run.

    Queued and paused runs are cancelled immediately. A running run is
    interrupted where it stands — even in the middle of a long phase — and
    its sandbox is stopped; `Run.cancel_requested` reports the in-between
    state. A run that already finished is returned unchanged.
    """
    state = _state(request)
    run = await state.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status in TERMINAL_STATUSES:
        return run
    updated = await state.store.request_cancel(run_id)
    if updated is None:
        raise HTTPException(status_code=404, detail="run not found")
    await state.recorder.emit(
        run_id,
        "run.status",
        message="cancelled" if updated.status is RunStatus.CANCELLED else "cancellation requested",
        data={"status": updated.status.value, "cancel_requested": True},
    )
    state.worker.wake()
    return updated


# ── quality exceptions ─────────────────────────────────────────────────────


@router.get("/quality-exceptions", response_model=list[QualityException])
async def list_quality_exceptions(
    request: Request, repo: str | None = None
) -> list[QualityException]:
    repo_ref = await _repo_ref(request, repo)
    return await _state(request).store.list_quality_exceptions(repo_ref)


@router.post(
    "/quality-exceptions", response_model=QualityException, status_code=status.HTTP_201_CREATED
)
async def add_quality_exception(
    payload: QualityExceptionCreate, request: Request, repo: str | None = None
) -> QualityException:
    repo_ref = await _repo_ref(request, repo)
    if payload.path is not None:
        try:
            check_glob(payload.path)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _state(request).store.add_quality_exception(repo_ref, payload)


@router.delete("/quality-exceptions/{exception_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_quality_exception(
    exception_id: str, request: Request, repo: str | None = None
) -> None:
    repo_ref = await _repo_ref(request, repo)
    if not await _state(request).store.delete_quality_exception(repo_ref, exception_id):
        raise HTTPException(status_code=404, detail="quality exception not found")


# ── repository static checks ───────────────────────────────────────────────


async def _repo_ref(request: Request, repo: str | None) -> str:
    repo = (repo or (await settings_for(request)).repo_default or "").strip()
    if not repo:
        raise HTTPException(
            status_code=400,
            detail="A repository is required. Connect a default repository first.",
        )
    return repo


def _repo_checks_config(rows: list[dict], setup_command: str) -> RepoChecksConfig:
    return RepoChecksConfig(
        checks=[RepoCheck(**row) for row in rows],
        setup_command=setup_command,
    )


@router.get("/repo-checks", response_model=RepoChecksConfig)
async def list_repo_checks(request: Request, repo: str | None = None) -> RepoChecksConfig:
    state = _state(request)
    repo_ref = await _repo_ref(request, repo)
    rows = await state.store.list_repo_checks(repo_ref)
    return _repo_checks_config(rows, await state.store.get_repo_checks_setup(repo_ref))


@router.put("/repo-checks", response_model=RepoChecksConfig)
async def update_repo_checks(
    payload: RepoChecksUpdate, request: Request, repo: str | None = None
) -> RepoChecksConfig:
    state = _state(request)
    repo_ref = await _repo_ref(request, repo)
    by_name: dict[str, RepoCheck] = {}
    for item in payload.checks:
        by_name[item.name] = item
    saved = await state.store.replace_repo_checks(
        repo_ref,
        [item.model_dump() for item in by_name.values()],
        setup_command=payload.setup_command,
    )
    return _repo_checks_config(saved, await state.store.get_repo_checks_setup(repo_ref))


@router.post("/repo-checks/discover", response_model=RepoChecksConfig)
async def discover_repo_checks(request: Request, repo: str | None = None) -> RepoChecksConfig:
    """Propose the lint, typecheck, and test commands the repository names itself.

    They come from its base branch and are saved. Manual checks are preserved.
    """
    state = _state(request)
    repo_ref = await _repo_ref(request, repo)
    existing = await state.store.list_repo_checks(repo_ref)
    manual = [RepoCheck(**row) for row in existing if row.get("source") == "manual"]
    manual_names = {c.name for c in manual}

    provider = get_repo_provider(await settings_for(request), repo_ref)
    try:
        files = await provider.root_files(repo_ref, COMMAND_FILES)
    except GitError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    discovered = [
        RepoCheck(name=spec.name, command=spec.command, stage=spec.stage, source="discovered")
        for spec in discover_checks(files)
    ]

    merged = manual + [c for c in discovered if c.name not in manual_names]
    saved = await state.store.replace_repo_checks(
        repo_ref,
        [c.model_dump() for c in merged],
        # Discovery only changes checks; keep the operator's setup command.
        setup_command=await state.store.get_repo_checks_setup(repo_ref),
    )
    return _repo_checks_config(saved, await state.store.get_repo_checks_setup(repo_ref))
