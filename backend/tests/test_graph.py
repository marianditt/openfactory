from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.models import InterruptStatus, RunCreate, RunStatus
from openfactory.store import Store
from openfactory.testing import FakeAgent, FixtureRepoProvider

REPO_ROOT = Path(__file__).resolve().parents[2]


register_repo_provider("fixture", FixtureRepoProvider)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        mirrors_dir=tmp_path / "mirrors",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        repo_connector="fixture",
        testing=True,
    )


async def test_fake_run_pauses_then_completes(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    bus = EventBus()
    recorder = EventRecorder(store, bus)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, FakeAgent(settings), checkpointer)

        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        assert paused.plan

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].body
        assert pending[0].kind.value == "agent_question"

        await store.answer_interrupt(run.id, pending[0].id, "Yes, add a test")

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert finished.commit_sha
        assert finished.summary

        workspace = settings.workspaces_dir / run.id
        diff, files = await FixtureRepoProvider(settings).diff(workspace)
        assert "factory_report.py" in diff
        assert "tests/test_factory_report.py" in files

        events = await store.list_events(run.id)
        types = [event.type for event in events]
        assert "phase.started" in types
        assert "interrupt.created" in types
        assert "artifact.updated" in types
        phases = {event.data.get("phase") for event in events if event.type == "phase.started"}
        assert {"intake", "plan", "clarify", "code", "commit", "done"} <= phases
