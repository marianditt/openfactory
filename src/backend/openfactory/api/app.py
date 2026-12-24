"""FastAPI application factory and lifespan wiring."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .. import __version__
from ..agents import get_agent_runner
from ..automation.runner import GraphRunner
from ..config import Settings
from ..connectors.plugins import load_plugins
from ..diagnostics import (
    memavailable_kb,
    memory_sampler,
    record,
    rss_kb,
    unclean_restart_evidence,
)
from ..events import EventBus, EventRecorder
from ..models import HealthResponse
from ..proxy import router as gateway_proxy_router
from ..readiness import RuntimeReadiness
from ..setup import effective_settings, seed_factory_settings
from ..store import Store
from ..worker import Worker
from .routes import health as api_health
from .routes import router


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    boot_id = uuid.uuid4().hex[:12]
    # Every boot builds a fresh settings snapshot; no process-global cache or
    # in-place mutation. The loader rebuilds it from env + database on demand
    # so cockpit setup switches take effect without a restart.
    settings = Settings()
    settings.ensure_dirs()
    load_plugins(settings)
    if settings.testing:
        # Explicit local test mode: register the fixture provider. Production
        # never reaches this branch and never imports the test factory.
        from ..testing import install_test_factory

        install_test_factory(settings)

    store = Store(settings.db_path)
    await store.init()
    restarts = await unclean_restart_evidence()
    await record(
        store,
        "backend.boot",
        source="lifespan",
        message="backend starting",
        data={
            "boot_id": boot_id,
            "version": __version__,
            "pid": os.getpid(),
            "agent_runtime": settings.agent_runtime,
            "model_connector": settings.model_connector,
            "testing": settings.testing,
            "rss_kb": rss_kb(),
            "memavailable_kb": memavailable_kb(),
            **(restarts or {}),
        },
    )
    if restarts and restarts.get("restart_count"):
        # RestartCount is per container: any count above zero at boot means
        # the previous process of THIS container died without the graceful
        # shutdown that would have recorded `backend.stopping`. Stale runs
        # recovered below were interrupted by that death.
        await record(
            store,
            "backend.unclean_shutdown",
            level="warning",
            source="lifespan",
            message=(
                "the previous backend instance died without a graceful "
                f"shutdown (container restart count {restarts['restart_count']}); "
                "likely a crash or the host kernel's OOM killer — check "
                "`journalctl -k` for an oom-kill line and free host memory"
            ),
            data={"boot_id": boot_id, **restarts},
        )
    # Cockpit setup choices are authoritative for non-secret configuration;
    # seed the database from the env/manifest on first boot of an existing
    # install, then build a fresh snapshot for the running process.
    await seed_factory_settings(settings, store)
    settings = await effective_settings(settings, store)
    async def settings_loader() -> Settings:
        return await effective_settings(Settings(), store)
    # Close orphaned agent sessions (crashed runs) and remove stray sandbox
    # containers before the worker claims anything; sessions of runs that can
    # still resume are kept on disk.
    from ..agents.runtime import reconcile_instances_detailed

    reconciliation = await reconcile_instances_detailed(settings, store)
    await record(
        store,
        "backend.reconcile",
        source="lifespan",
        message="startup reconciliation complete",
        data={
            "boot_id": boot_id,
            "closed_instances": reconciliation["closed"],
            "closed_instance_count": len(reconciliation["closed"]),
            "stray_containers_removed": reconciliation["stray_containers_removed"],
            "gate_copies_removed": reconciliation.get("gate_copies_removed", 0),
        },
    )
    bus = EventBus()
    recorder = EventRecorder(store, bus)
    # One wiring path for all five roles: each role's runner comes from the
    # same factory with its own per-agent model override and test double.
    agent = get_agent_runner(settings, store=store, agent="implementer")
    planner = get_agent_runner(settings, store=store, agent="planner")
    orchestrator = get_agent_runner(settings, store=store, agent="orchestrator")
    tester = get_agent_runner(settings, store=store, agent="tester")
    reviewer = get_agent_runner(settings, store=store, agent="reviewer")

    # Drop gateway tokens whose runs are long gone, then hand every live
    # component the same async client.
    pruned = await store.prune_gateway_tokens()
    if pruned:
        await record(
            store,
            "gateway.tokens_pruned",
            source="lifespan",
            message=f"pruned {pruned} expired gateway token(s)",
            data={"boot_id": boot_id, "count": pruned},
        )
    http_client = httpx.AsyncClient(timeout=None)
    app.state.http = http_client

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            agent,
            checkpointer,
            planner=planner,
            orchestrator=orchestrator,
            tester=tester,
            reviewer=reviewer,
            settings_loader=settings_loader,
        )
        worker = Worker(
            store,
            recorder,
            runner,
            RuntimeReadiness(settings, settings_loader=settings_loader),
        )

        app.state.settings = settings
        app.state.settings_loader = settings_loader
        app.state.store = store
        app.state.bus = bus
        app.state.recorder = recorder
        app.state.worker = worker
        app.state.runner = runner

        await worker.start()
        # Memory telemetry: the growth curve that ends in a kernel OOM kill
        # becomes a handful of `backend.memory` rows instead of a mystery.
        sampler = asyncio.create_task(
            memory_sampler(store), name="openfactory-memory-sampler"
        )
        await record(
            store,
            "backend.ready",
            source="lifespan",
            message="backend ready",
            data={"boot_id": boot_id},
        )
        try:
            yield
        finally:
            await record(
                store,
                "backend.stopping",
                source="lifespan",
                message="backend shutting down",
                data={"boot_id": boot_id},
            )
            sampler.cancel()
            await worker.stop()
            await http_client.aclose()
            await record(
                store,
                "backend.stopped",
                source="lifespan",
                message="backend stopped",
                data={"boot_id": boot_id},
            )


def create_app() -> FastAPI:
    app = FastAPI(
        title="OpenFactory",
        version=__version__,
        description="A cockpit-driven factory for agentic software development.",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    # The sandbox-facing model gateway: per-run tokens in, provider keys out.
    app.include_router(gateway_proxy_router)

    @app.get("/")
    async def root() -> dict[str, str]:
        return {"name": "openfactory", "docs": "/docs", "api": "/api"}

    @app.get("/health", response_model=HealthResponse, include_in_schema=False)
    async def health_alias(request: Request) -> HealthResponse:
        """The conventional health path, answering what `/api/health` answers.

        Generic pollers (container orchestrators, uptime monitors, anything an
        operator points at the factory) probe `/health` by convention; the
        API-prefixed route is the documented one, this alias keeps the
        convention working instead of 404ing.
        """
        return await api_health(request)

    return app


app = create_app()
