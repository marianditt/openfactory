from pathlib import Path

import pytest

from openfactory.db import connect, init_db
from openfactory.models import (
    InterruptKind,
    InterruptStatus,
    IssueLink,
    RunCreate,
    RunStatus,
    RunWorkflow,
)
from openfactory.store import Store


@pytest.fixture
async def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    return store


async def test_create_and_claim_run(store: Store) -> None:
    run = await store.create_run(RunCreate(task="Add a health check"))
    assert run.status is RunStatus.QUEUED

    claimed = await store.claim_next()
    assert claimed is not None
    assert claimed.id == run.id
    assert claimed.status is RunStatus.RUNNING
    # Nothing else to claim.
    assert await store.claim_next() is None


async def test_events_are_sequenced(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    first = await store.append_event(run.id, "log", message="one")
    second = await store.append_event(run.id, "log", message="two")
    assert first.seq == 1
    assert second.seq == 2

    events = await store.list_events(run.id)
    assert [event.message for event in events] == ["one", "two"]
    tail = await store.list_events(run.id, after_id=first.id)
    assert [event.message for event in tail] == ["two"]


async def test_interrupt_answer_requeues(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    claimed = await store.claim_next()
    assert claimed is not None
    await store.update_run(run.id, status=RunStatus.NEEDS_INPUT)

    interrupt = await store.create_interrupt(
        run.id, InterruptKind.AGENT_QUESTION, "Question?", body="Should I add tests?"
    )
    answered = await store.answer_interrupt(run.id, interrupt.id, "Yes, add tests")
    assert answered is not None
    assert answered.status is InterruptStatus.ANSWERED
    assert answered.response == "Yes, add tests"

    refreshed = await store.get_run(run.id)
    assert refreshed is not None
    assert refreshed.status is RunStatus.QUEUED
    assert refreshed.resume is True
    assert refreshed.resume_interrupt_id == interrupt.id

    with pytest.raises(ValueError):
        await store.answer_interrupt(run.id, interrupt.id, "again")


async def test_cancel_queued_run(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    cancelled = await store.request_cancel(run.id)
    assert cancelled is not None
    assert cancelled.status is RunStatus.CANCELLED


async def test_cancel_paused_run_closes_its_interrupt(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    claimed = await store.claim_next()
    assert claimed is not None
    await store.update_run(run.id, status=RunStatus.NEEDS_INPUT)
    interrupt = await store.create_interrupt(
        run.id, InterruptKind.AGENT_QUESTION, "Question?", body="Keep going?"
    )

    cancelled = await store.request_cancel(run.id)

    assert cancelled is not None
    assert cancelled.status is RunStatus.CANCELLED
    assert cancelled.awaiting_interrupt_id is None
    refreshed = await store.get_interrupt(interrupt.id)
    assert refreshed is not None
    assert refreshed.status is InterruptStatus.CANCELLED


async def test_cancel_of_a_running_run_only_flags_it(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    claimed = await store.claim_next()
    assert claimed is not None

    requested = await store.request_cancel(run.id)

    assert requested is not None
    assert requested.status is RunStatus.RUNNING
    assert requested.cancel_requested is True
    assert await store.is_cancel_requested(run.id) is True


async def test_cancel_of_a_terminal_run_is_a_noop(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    await store.finish_run(run.id, RunStatus.SUCCEEDED)

    after = await store.request_cancel(run.id)

    assert after is not None
    assert after.status is RunStatus.SUCCEEDED
    assert after.cancel_requested is False


async def test_finishing_a_run_clears_a_stale_cancel_request(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    await store.claim_next()
    await store.request_cancel(run.id)

    finished = await store.finish_run(run.id, RunStatus.FAILED, error="boom")

    assert finished is not None
    assert finished.cancel_requested is False


async def test_plan_workflow_and_issue_links_roundtrip(store: Store) -> None:
    """The plan run's workflow discriminator and filed-issue links persist."""
    run = await store.create_run(
        RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
    )
    assert run.workflow is RunWorkflow.PLAN

    # An omitted workflow is the coding pipeline, never guessed.
    plain = await store.create_run(RunCreate(task="Add a health check"))
    assert plain.workflow is RunWorkflow.IMPLEMENT

    links = [
        IssueLink(title="Add the report module", url="https://x.test/1", number=1,
                  label="Reporting for the demo app"),
        IssueLink(title="Cover it with a test", url="https://x.test/2", number=2,
                  label="Reporting for the demo app"),
    ]
    finished = await store.finish_run(
        run.id, RunStatus.SUCCEEDED, summary="2 issue(s) filed", issue_links=links
    )
    assert finished is not None
    assert finished.issue_links == links

    # A later update without links preserves the filed ones: the issues exist
    # on the tracker whether or not the run's row is touched again.
    await store.update_run(run.id, summary="refreshed")
    again = await store.get_run(run.id)
    assert again is not None
    assert again.issue_links == links


async def test_garbage_rows_decode_to_defaults(tmp_path: Path) -> None:
    """Legacy or tampered rows never crash a read; they degrade safely."""
    db_path = tmp_path / "garbage.db"
    await init_db(db_path)
    async with connect(db_path) as conn:
        await conn.execute(
            "INSERT INTO runs (id, status, task, workflow, issue_links, created_at, "
            "updated_at) VALUES ('run_bad', 'queued', 'task', 'weird', 'not json', "
            "'2024-01-01T00:00:00Z', '2024-01-01T00:00:00Z')"
        )
        await conn.commit()

    store = Store(db_path)
    await store.init()
    run = await store.get_run("run_bad")
    assert run is not None
    # An unknown workflow executes the coding pipeline; unusable links read
    # as "nothing was filed yet".
    assert run.workflow is RunWorkflow.IMPLEMENT
    assert run.issue_links == []


async def test_factory_setting_round_trip(store: Store) -> None:
    assert await store.get_factory_setting("missing") is None
    await store.set_factory_settings({"repo_checks_configured:owner/name": "1", "x": "y"})
    assert await store.get_factory_setting("repo_checks_configured:owner/name") == "1"
    assert await store.get_factory_setting("x") == "y"
    # plural API still works
    assert (await store.get_factory_settings())["x"] == "y"


async def test_migration_adds_cancel_requested(tmp_path: Path) -> None:
    """Databases created before the flag existed gain the column."""
    db_path = tmp_path / "legacy.db"
    legacy_columns = (
        "id TEXT PRIMARY KEY, status TEXT NOT NULL, task TEXT NOT NULL, repo TEXT, "
        "issue TEXT, branch TEXT, commit_sha TEXT, base_sha TEXT, plan TEXT, "
        "summary TEXT, error TEXT, pr_url TEXT, pr_number INTEGER, pr_state TEXT, "
        "merged_sha TEXT, awaiting_interrupt_id TEXT, resume INTEGER NOT NULL "
        "DEFAULT 0, resume_interrupt_id TEXT, created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, started_at TEXT, finished_at TEXT"
    )
    async with connect(db_path) as conn:
        await conn.execute(f"CREATE TABLE runs ({legacy_columns})")
        await conn.commit()

    await init_db(db_path)

    async with connect(db_path) as conn:
        cursor = await conn.execute("PRAGMA table_info(runs)")
        names = {row["name"] for row in await cursor.fetchall()}
    assert "cancel_requested" in names
    # The plan workflow's columns arrive the same way.
    assert "workflow" in names
    assert "issue_links" in names
    async with connect(db_path) as conn:
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
        tables = {row["name"] for row in await cursor.fetchall()}
    assert "system_events" in tables

    # The migrated column behaves: a run row can carry and drop the flag.
    store = Store(db_path)
    await store.init()
    run = await store.create_run(RunCreate(task="task"))
    await store.claim_next()
    await store.request_cancel(run.id)
    assert await store.is_cancel_requested(run.id) is True
    await store.finish_run(run.id, RunStatus.CANCELLED, error="cancelled by user")
    assert await store.is_cancel_requested(run.id) is False


async def test_system_events_append_list_and_filter(store: Store) -> None:
    boot = await store.append_system_event(
        "backend.boot", source="lifespan", message="starting",
        data={"boot_id": "boot-1", "version": "1.0"},
    )
    await store.append_system_event("backend.ready", data={"boot_id": "boot-1"})
    stale = await store.append_system_event(
        "runs.stale_recovered",
        level="warning",
        run_id="run_1",
        message="marked 1 stale running run(s) as failed",
        data={"count": 1, "run_ids": ["run_1"]},
    )

    assert boot.id < stale.id
    assert boot.created_at <= stale.created_at
    records = await store.list_system_events()
    assert [record.kind for record in records] == [
        "backend.boot", "backend.ready", "runs.stale_recovered"
    ]
    assert [record.kind for record in await store.list_system_events(kind="backend.boot")] == [
        "backend.boot"
    ]
    assert [record.kind for record in await store.list_system_events(after_id=boot.id)] == [
        "backend.ready", "runs.stale_recovered"
    ]
    assert stale.level == "warning"
    assert stale.run_id == "run_1"
    assert stale.data == {"count": 1, "run_ids": ["run_1"]}


async def test_stale_recovery_reports_affected_run_ids(store: Store) -> None:
    run = await store.create_run(RunCreate(task="interrupted"))
    await store.claim_next()
    await store.create_run(RunCreate(task="still queued"))

    count, ids = await store.fail_stale_running_detailed()

    assert count == 1
    assert ids == [run.id]
    refreshed = await store.get_run(run.id)
    assert refreshed is not None
    assert refreshed.status is RunStatus.FAILED
    assert refreshed.error == "backend restarted while the run was executing"
    # All stale runs were terminalized; a second boot finds nothing.
    assert await store.fail_stale_running() == 0


async def test_repo_checks_setup_command_round_trip(store: Store) -> None:
    assert await store.get_repo_checks_setup("owner/repo") == ""

    await store.replace_repo_checks("owner/repo", [], setup_command="  uv sync --all-extras  ")
    assert await store.get_repo_checks_setup("owner/repo") == "uv sync --all-extras"

    # Replacing checks without the argument leaves the setup command untouched.
    await store.replace_repo_checks("owner/repo", [])
    assert await store.get_repo_checks_setup("owner/repo") == "uv sync --all-extras"

    await store.set_repo_checks_setup("owner/repo", "make install")
    assert await store.get_repo_checks_setup("owner/repo") == "make install"


async def _old_install(path: Path, settings: dict[str, str], chosen: dict[str, str]) -> None:
    """A database as the releases with an API key left it."""
    await init_db(path)
    async with connect(path) as conn:
        await conn.execute("PRAGMA user_version = 0")
        await conn.execute("CREATE TABLE agent_settings (agent TEXT PRIMARY KEY, model TEXT)")
        await conn.execute("CREATE TABLE gateway_tokens (token_hash TEXT PRIMARY KEY)")
        await conn.executemany("INSERT INTO agent_settings VALUES (?, ?)", chosen.items())
        await conn.executemany(
            "INSERT INTO factory_settings (key, value, updated_at) VALUES (?, ?, '')",
            settings.items(),
        )
        await conn.commit()


async def test_an_upgrade_keeps_every_agents_model(tmp_path: Path) -> None:
    path = tmp_path / "openfactory.db"
    await _old_install(
        path,
        {
            "agent_runtime": "opencode",
            "model_connector": "opencode-go",
            "zen_tester_model": "glm-5.3",
            "repo_default": "acme/widgets",
        },
        {"implementer": "kimi-k3"},
    )
    store = Store(path)
    for _boot in range(2):
        await store.init()
        models = {
            agent: [choice.model for choice in await store.get_agent_models(agent)]
            for agent in ("implementer", "tester", "implementation_reviewer", "plan_reviewer")
        }
        assert models == {
            "implementer": ["opencode-go/kimi-k3"],
            "tester": ["opencode-go/glm-5.3"],
            "implementation_reviewer": ["opencode-go/claude-opus-5"],
            "plan_reviewer": ["opencode-go/claude-opus-5"],
        }
        assert await store.get_factory_settings() == {"repo_default": "acme/widgets"}
        assert await store.get_logins() == {}


async def test_an_upgrade_drops_the_models_of_a_custom_endpoint(tmp_path: Path) -> None:
    path = tmp_path / "openfactory.db"
    settings = {"agent_runtime": "opencode", "model_connector": "openai-compatible"}
    await _old_install(path, settings, {"implementer": "local-model"})
    store = Store(path)
    await store.init()
    assert await store.get_agent_models("implementer") == []


async def test_an_upgrade_names_the_two_reviewers_apart(tmp_path: Path) -> None:
    """Models and history stored for `reviewer` move to the role they belong to."""
    path = tmp_path / "openfactory.db"
    store = Store(path)
    await store.init()
    names = {"implement": "implementation_reviewer", "plan": "plan_reviewer"}
    runs = {}
    quoted = 'the word "reviewer" in a text'
    for workflow in names:
        run = runs[workflow] = await store.create_run(RunCreate(task="T", workflow=workflow))
        await store.append_event(
            run.id, "phase.started", message="m", data={"phase": "reviewer", "note": quoted}
        )
        await store.create_interrupt(
            run.id, InterruptKind.ESCALATION, "t", payload={"origin": "reviewer"}
        )
    async with connect(path) as conn:
        await conn.execute("INSERT INTO agent_models VALUES ('reviewer', 0, 'claude', 'opus')")
        await conn.execute("PRAGMA user_version = 0")
        await conn.commit()

    for _boot in range(2):
        await store.init()
        for workflow, name in names.items():
            event = (await store.list_events(runs[workflow].id))[-1]
            assert event.data == {"phase": name, "note": quoted}
            (interrupt,) = await store.list_interrupts(runs[workflow].id)
            assert interrupt.payload == {"origin": name}
            assert [choice.model for choice in await store.get_agent_models(name)] == ["opus"]
        assert await store.get_agent_models("reviewer") == []
