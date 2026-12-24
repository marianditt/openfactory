"""HTTP API: runs, SSE, interrupts, diff, health."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse

from .. import __version__
from ..automation.graph import PR_REVIEW_CHOICES, PR_REVIEW_REJECT
from ..automation.plan import PLAN_CHOICES
from ..config import settings_for
from ..connectors.github import issue_number
from ..connectors.models import (
    available_model_connectors,
    connector_models,
    connector_requires_key,
    preflight_model,
)
from ..connectors.repos import GitError, get_repo_provider
from ..diagnostics import record
from ..models import (
    GATE_CHOICES,
    TERMINAL_STATUSES,
    AgentModelInfo,
    AgentModelUpdate,
    AgentPublic,
    ConnectorOption,
    DiffResponse,
    Event,
    FactoryReadiness,
    HealthResponse,
    Interrupt,
    InterruptKind,
    InterruptResponse,
    InterruptStatus,
    IssuePublic,
    PublicConfig,
    RepoCheck,
    RepoChecksConfig,
    RepoChecksUpdate,
    Run,
    RunCreate,
    RunStatus,
    RuntimeOption,
    RunWorkflow,
    SetupConnectorUpdate,
    SetupRepositoryUpdate,
    SetupRuntimeUpdate,
    SystemEvent,
    SystemUpgrade,
    SystemUpgradeRequest,
    SystemVersion,
)
from ..opencode.bundle import FACTORY_AGENT_SKILLS, resolved_agent_skills
from ..runtimes import runtime_connected, runtime_options
from ..setup import (
    SetupError,
    connect_repository,
    connect_runtime,
    disconnect_repository,
    disconnect_runtime,
    factory_readiness,
    switch_model_connector,
)
from ..system import UpgradeError, start_upgrade, version_status

router = APIRouter(prefix="/api")


def _state(request: Request):
    return request.app.state


@router.get("/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings = await settings_for(request)
    model = settings.implementer_model_id
    store = getattr(_state(request), "store", None)
    if store is not None:
        # The implementer's effective model: the operator's database choice,
        # if any, else the connector default.
        model = await store.get_agent_model("implementer") or model
    return HealthResponse(
        status="ok",
        version=__version__,
        agent="test" if settings.testing else settings.agent_runtime,
        agent_runtime=settings.agent_runtime,
        model=model,
        model_connector=settings.model_connector,
    )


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


async def _agent_public(
    name: str, skill: str, settings, store, models: list[str]
) -> AgentPublic:
    # Each agent rides its own gateway alias and default model; the operator's
    # database choice (if any) wins over the connector default.
    default = settings.model_id_for(name)
    chosen = await store.get_agent_model(name) if store is not None else None
    current = chosen or default
    return AgentPublic(
        name=name,
        skill=skill,
        model=AgentModelInfo(
            current=current,
            default=default,
            # Every id the picker can offer: the connector's catalog plus the
            # bindings already in force, so the current choice stays
            # selectable even when both catalog sources hide it. The
            # preflight, not this list, decides what can be saved.
            available=sorted({*models, current, default}),
        ),
    )


@router.get("/agents", response_model=list[AgentPublic])
async def list_agents(request: Request) -> list[AgentPublic]:
    """Every agent the factory runs: its skill and its model choice.

    `available` is every id the picker can offer: the connector's catalog —
    its live `/models` listing merged best-effort with OpenCode's published
    catalog — plus the bindings in force. `model.current` reflects the
    database choice, which the next run uses; the per-model preflight
    decides whether a switch can be saved, so a model the listing omits
    still gets its chance.
    """
    state = _state(request)
    settings = await settings_for(request)
    store = getattr(state, "store", None)
    # One catalog fetch serves every agent: the connector's offer is not
    # per-agent, and the upstream listing is too slow to ask for twice.
    models = await connector_models(settings)
    return [
        await _agent_public(name, skill, settings, store, models)
        for name, skill in resolved_agent_skills().items()
    ]


@router.put("/agents/{name}/model", response_model=AgentPublic)
async def set_agent_model(
    name: str, payload: AgentModelUpdate, request: Request
) -> AgentPublic:
    """Switch one agent's model after a one-token preflight.

    Any id may be tried — including ones the catalog listings omit. The
    preflight runs against the provider before the choice is persisted, so
    an excluded model, an exhausted free allowance, or a rejected key is
    reported here instead of failing the next run.
    """
    state = _state(request)
    settings = await settings_for(request)
    store = getattr(state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="the store is not available")
    readiness = factory_readiness(settings)
    if not settings.testing and not readiness.ready:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Activate the factory in setup before changing agent models.",
        )
    skills = resolved_agent_skills()
    if name not in skills:
        raise HTTPException(status_code=404, detail=f"unknown agent {name!r}")

    model = payload.model.strip()
    check = await preflight_model(settings, model)
    if not check.ok:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=check.message)
    await store.set_agent_model(name, model)
    models = await connector_models(settings)
    return await _agent_public(name, skills[name], settings, store, models)


def _runtime_options(settings) -> list[RuntimeOption]:
    return [
        RuntimeOption(
            name=runtime.name,
            label=runtime.label,
            description=runtime.description,
            available=runtime.available,
            connected=runtime.available and runtime_connected(settings, runtime.name),
        )
        for runtime in runtime_options()
    ]


def _connector_options() -> list[ConnectorOption]:
    return [
        ConnectorOption(name=connector.name, description=connector.description)
        for connector in available_model_connectors().values()
    ]


@router.get("/config", response_model=PublicConfig)
async def config(request: Request) -> PublicConfig:
    settings = await settings_for(request)
    readiness = factory_readiness(settings)
    return PublicConfig(
        agent="test" if settings.testing else settings.agent_runtime,
        agent_runtime=settings.agent_runtime,
        version=__version__,
        model=settings.implementer_model_id,
        sandbox_enabled=not settings.testing,
        model_connector=settings.model_connector,
        model_requires_key=connector_requires_key(settings.model_connector),
        repo_connector=settings.repo_connector,
        repo_default=settings.repo_default,
        github_configured=bool(settings.github_token),
        pr_review=settings.pr_review,
        virtual_keys=settings.sandbox_virtual_keys,
        attempts=settings.attempts,
        ready=readiness.ready,
        missing=readiness.missing,
        runtime_connected=readiness.runtime_connected,
        repo_connected=readiness.repo_connected,
        agents=list(FACTORY_AGENT_SKILLS),
        runtimes=_runtime_options(settings),
        model_connectors=_connector_options(),
    )


@router.put("/setup/runtime", response_model=FactoryReadiness)
async def setup_runtime(payload: SetupRuntimeUpdate, request: Request) -> FactoryReadiness:
    """Connect or replace the agent runtime (write-only credential)."""
    state = _state(request)
    store = getattr(state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="the store is not available")
    try:
        return await connect_runtime(await settings_for(request), store, payload)
    except SetupError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.delete("/setup/runtime", response_model=FactoryReadiness)
async def remove_runtime(request: Request) -> FactoryReadiness:
    state = _state(request)
    store = getattr(state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="the store is not available")
    return await disconnect_runtime(await settings_for(request), store)


@router.put("/setup/connector", response_model=FactoryReadiness)
async def setup_connector(
    payload: SetupConnectorUpdate, request: Request
) -> FactoryReadiness:
    """Switch the model connector preset (applies immediately, no restart)."""
    state = _state(request)
    store = getattr(state, "store", None)
    if store is None:
        raise HTTPException(status_code=503, detail="the store is not available")
    try:
        return await switch_model_connector(await settings_for(request), store, payload)
    except SetupError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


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


def _require_activated(settings) -> None:
    readiness = factory_readiness(settings)
    if not settings.testing and not readiness.ready:
        raise HTTPException(
            status_code=409,
            detail=(
                "The factory is not activated yet. Connect "
                + " and ".join(
                    "an agent runtime" if item == "agent_runtime" else "a repository"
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
    _require_activated(await settings_for(request))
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
    _require_activated(settings)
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
    _require_activated(await settings_for(request))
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
    _require_activated(await settings_for(request))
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
    if interrupt.kind is InterruptKind.ESCALATION:
        return GATE_CHOICES
    return PLAN_CHOICES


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
    if (
        interrupt.status is InterruptStatus.PENDING
        and interrupt.kind in _DECISION_KINDS
        and payload.response not in _allowed_choices(interrupt)
    ):
        choices = ", ".join(f"'{choice}'" for choice in _allowed_choices(interrupt))
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "This decision accepts only its defined choices "
                f"({choices}). Free text answers are only for agent questions."
            ),
        )
    # The optional note is the escalation's alone: it is delivered to the
    # orchestrator's next round when the choice is Continue. No other
    # decision kind accepts one — its answer must stay a pure action.
    prompt = (payload.prompt or "").strip() or None
    if prompt is not None and interrupt.kind is not InterruptKind.ESCALATION:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "Only an escalation decision carries an optional note for "
                "the orchestrator."
            ),
        )
    try:
        answered = await state.store.answer_interrupt(
            run_id, interrupt_id, payload.response, prompt=prompt
        )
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


@router.post("/runs/{run_id}/pull-request/sync", response_model=Run)
async def sync_pull_request(run_id: str, request: Request) -> Run:
    """Refresh the stored PR state from the repository provider."""
    state = _state(request)
    run = await state.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if not run.pr_number:
        raise HTTPException(status_code=409, detail="this run has no pull request")
    provider = get_repo_provider(await settings_for(request), run.repo)
    if not provider.supports_pull_requests:
        raise HTTPException(status_code=409, detail="the repository provider has no pull requests")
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
    run = await state.store.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if not run.pr_number:
        raise HTTPException(status_code=409, detail="this run has no pull request")
    if run.pr_state == "merged":
        raise HTTPException(
            status_code=409, detail=f"PR #{run.pr_number} is already merged"
        )

    if run.awaiting_interrupt_id:
        interrupt = await state.store.get_interrupt(run.awaiting_interrupt_id)
        if (
            interrupt is not None
            and interrupt.status is InterruptStatus.PENDING
            and interrupt.kind is InterruptKind.PR_REVIEW
        ):
            try:
                await state.store.answer_interrupt(run_id, interrupt.id, PR_REVIEW_REJECT)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            await state.recorder.emit(
                run_id,
                "interrupt.answered",
                message=PR_REVIEW_REJECT,
                data={"interrupt_id": interrupt.id, "response": PR_REVIEW_REJECT},
            )
            state.worker.wake()
            return await state.store.get_run(run_id) or run

    provider = get_repo_provider(await settings_for(request), run.repo)
    if not provider.supports_pull_requests:
        raise HTTPException(status_code=409, detail="the repository provider has no pull requests")
    try:
        pr = await provider.close_pull_request(run.repo, run.pr_number)
    except GitError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    updated = await state.store.update_run(run_id, pr_state=pr.state or "closed")
    await state.recorder.emit(
        run_id,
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
    """Discover common static checks for a repo and persist them.

    Strategies look for common project markers (ruff/pyproject, Makefile
    targets, npm scripts, pytest). Manual checks are preserved.
    """
    from ..checks import discover_checks

    state = _state(request)
    repo_ref = await _repo_ref(request, repo)
    existing = await state.store.list_repo_checks(repo_ref)
    manual = [RepoCheck(**row) for row in existing if row.get("source") == "manual"]
    manual_names = {c.name for c in manual}

    workspace = None
    workspaces_dir = (await settings_for(request)).workspaces_dir
    if workspaces_dir.exists():
        candidates = sorted(
            workspaces_dir.glob("run_*"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for c in candidates:
            if (
                (c / ".git").exists()
                or (c / "pyproject.toml").exists()
                or (c / "package.json").exists()
                or (c / "Makefile").exists()
            ):
                workspace = c
                break
    if workspace is None:
        workspace = Path.cwd()

    discovered: list[RepoCheck] = []
    for spec in discover_checks(workspace):
        if spec.name in manual_names:
            continue
        discovered.append(
            RepoCheck(
                name=spec.name,
                command=spec.command,
                stage=spec.stage,
                source="discovered",
            )
        )

    merged = manual + [c for c in discovered if c.name not in manual_names]
    saved = await state.store.replace_repo_checks(
        repo_ref,
        [c.model_dump() for c in merged],
        # Discovery only changes checks; keep the operator's setup command.
        setup_command=await state.store.get_repo_checks_setup(repo_ref),
    )
    return _repo_checks_config(saved, await state.store.get_repo_checks_setup(repo_ref))
