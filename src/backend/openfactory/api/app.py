"""FastAPI application factory and lifespan wiring."""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from .. import __version__, egress
from ..accounts import Accounts
from ..agents import get_agent_runner
from ..agents.sessions import reconcile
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
from ..readiness import RuntimeReadiness
from ..setup import effective_settings, remove_obsolete_env, seed_factory_settings
from ..store import Store
from ..upgrade_cleanup import clean_after_upgrade, run_docker
from ..worker import Worker
from .routes import health as api_health
from .routes import router


def _boot_settings() -> Settings:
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
    return settings


async def _record_lifecycle(
    store: Store, boot_id: str, kind: str, message: str
) -> None:
    await record(store, kind, source="lifespan", message=message, data={"boot_id": boot_id})


async def _record_boot(store: Store, settings: Settings, boot_id: str) -> None:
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
            "testing": settings.testing,
            "rss_kb": rss_kb(),
            "memavailable_kb": memavailable_kb(),
            **(restarts or {}),
        },
    )
    if restarts and restarts.get("restart_count"):
        await _record_unclean_shutdown(store, boot_id, restarts)


async def _record_unclean_shutdown(store: Store, boot_id: str, restarts: dict) -> None:
    # RestartCount is per container: any count above zero at boot means the
    # previous process of THIS container died without the graceful shutdown
    # that would have recorded `backend.stopping`. Stale runs recovered below
    # were interrupted by that death.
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


async def _seeded_settings(settings: Settings, store: Store) -> Settings:
    # Cockpit setup choices are authoritative for non-secret configuration;
    # seed the database from the env/manifest on first boot of an existing
    # install, then build a fresh snapshot for the running process.
    remove_obsolete_env(settings.env_file_path)
    await seed_factory_settings(settings, store)
    return await effective_settings(settings, store)


async def _reconciled_accounts(settings: Settings, store: Store, boot_id: str) -> Accounts:
    # Close orphaned agent sessions (crashed runs) and remove stray sandbox
    # containers before the worker claims anything; sessions of runs that can
    # still resume are kept on disk.
    accounts = Accounts(settings, store)
    reconciliation = await reconcile(accounts)
    await record(
        store,
        "backend.reconcile",
        source="lifespan",
        message="startup reconciliation complete",
        data={
            "boot_id": boot_id,
            **reconciliation,
        },
    )
    return accounts


def _agent_runners(settings: Settings, store: Store) -> dict:
    # One wiring path for all six roles: each role's runner comes from the
    # same factory with its own per-agent model override and test double.
    roles = {
        "agent": "implementer",
        "planner": "planner",
        "orchestrator": "orchestrator",
        "tester": "tester",
        "implementation_reviewer": "implementation_reviewer",
        "plan_reviewer": "plan_reviewer",
    }
    return {
        name: get_agent_runner(settings, store=store, agent=role) for name, role in roles.items()
    }


async def _clean_after_upgrade(settings: Settings, store: Store, boot_id: str) -> None:
    report = await clean_after_upgrade(
        settings, run_docker, helper_timeout=600, attempts=5, retry_delay=5
    )
    await record(
        store,
        "backend.upgrade_cleanup",
        level="warning" if report.failed else "info",
        source="lifespan",
        message=(
            f"upgrade cleanup removed {len(report.removed)}, "
            f"could not remove {len(report.failed)}"
        ),
        data={"boot_id": boot_id, "removed": report.removed, "failed": report.failed},
    )


@asynccontextmanager
async def _upgrade_cleanup(settings: Settings, store: Store, boot_id: str):
    """The cleanup of a release install, in the background while the app serves."""
    if not settings.self_image or settings.testing:
        yield
        return
    task = asyncio.create_task(
        _clean_after_upgrade(settings, store, boot_id), name="openfactory-upgrade-cleanup"
    )
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@asynccontextmanager
async def _serving(worker: Worker, store: Store, boot_id: str, proxy):
    """The worker and memory telemetry, for as long as the app serves."""
    await worker.start()
    # Memory telemetry: the growth curve that ends in a kernel OOM kill
    # becomes a handful of `backend.memory` rows instead of a mystery.
    sampler = asyncio.create_task(memory_sampler(store), name="openfactory-memory-sampler")
    await _record_lifecycle(store, boot_id, "backend.ready", "backend ready")
    try:
        yield
    finally:
        await _record_lifecycle(store, boot_id, "backend.stopping", "backend shutting down")
        sampler.cancel()
        await worker.stop()
        if proxy is not None:
            proxy.close()
        await _record_lifecycle(store, boot_id, "backend.stopped", "backend stopped")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    boot_id = uuid.uuid4().hex[:12]
    settings = _boot_settings()
    store = Store(settings.db_path)
    await store.init()
    await _record_boot(store, settings, boot_id)
    settings = await _seeded_settings(settings, store)

    async def settings_loader() -> Settings:
        return await effective_settings(Settings(), store)

    accounts = await _reconciled_accounts(settings, store, boot_id)
    bus = EventBus()
    recorder = EventRecorder(store, bus)
    agents = _agent_runners(settings, store)
    # The agents' only way out; the test factory's agents need none.
    proxy = None if settings.testing else await egress.serve()
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            checkpointer=checkpointer,
            settings_loader=settings_loader,
            **agents,
        )
        worker = Worker(
            store,
            recorder,
            runner,
            RuntimeReadiness(settings, store, settings_loader=settings_loader),
        )

        app.state.settings = settings
        app.state.settings_loader = settings_loader
        app.state.store = store
        app.state.accounts = accounts
        app.state.bus = bus
        app.state.recorder = recorder
        app.state.worker = worker
        app.state.runner = runner

        async with (
            _serving(worker, store, boot_id, proxy),
            _upgrade_cleanup(settings, store, boot_id),
        ):
            yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="OpenFactory",
        version=__version__,
        description="A cockpit-driven factory for agentic software development.",
        lifespan=lifespan,
    )
    app.include_router(router)

    @app.get("/")
    async def root() -> dict[str, str]:
        return {"name": "openfactory", "docs": "/docs", "api": "/api"}

    @app.get("/health", response_model=HealthResponse, include_in_schema=False)
    async def health_alias() -> HealthResponse:
        """The conventional health path, answering what `/api/health` answers.

        Generic pollers (container orchestrators, uptime monitors, anything an
        operator points at the factory) probe `/health` by convention; the
        API-prefixed route is the documented one, this alias keeps the
        convention working instead of 404ing.
        """
        return await api_health()

    return app


app = create_app()
