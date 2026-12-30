"""SQLite connection helpers and schema."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id                    TEXT PRIMARY KEY,
    status                TEXT NOT NULL,
    task                  TEXT NOT NULL,
    workflow              TEXT NOT NULL DEFAULT 'implement',
    repo                  TEXT,
    issue                 TEXT,
    branch                TEXT,
    commit_sha            TEXT,
    base_sha              TEXT,
    plan                  TEXT,
    summary               TEXT,
    error                 TEXT,
    pr_url                TEXT,
    pr_number             INTEGER,
    pr_state              TEXT,
    merged_sha            TEXT,
    issue_links           TEXT,
    awaiting_interrupt_id TEXT,
    resume                INTEGER NOT NULL DEFAULT 0,
    resume_interrupt_id   TEXT,
    cancel_requested      INTEGER NOT NULL DEFAULT 0,
    resume_verify         INTEGER NOT NULL DEFAULT 0,
    excepted_findings     INTEGER NOT NULL DEFAULT 0,
    continue_checkpoint   INTEGER NOT NULL DEFAULT 0,
    computing_seconds     REAL NOT NULL DEFAULT 0,
    scheduling_time       REAL NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    started_at            TEXT,
    finished_at           TEXT
);

CREATE INDEX IF NOT EXISTS idx_runs_status_created
    ON runs (status, created_at);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id     TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    type       TEXT NOT NULL,
    level      TEXT NOT NULL DEFAULT 'info',
    message    TEXT,
    data       TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES runs (id)
);

CREATE INDEX IF NOT EXISTS idx_events_run_id
    ON events (run_id, id);

-- The full report of the run's last failed quality gate.
CREATE TABLE IF NOT EXISTS quality_reports (
    run_id     TEXT PRIMARY KEY,
    report     TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Quality findings a human excepted, per repository ('' for runs without one).
CREATE TABLE IF NOT EXISTS quality_exceptions (
    id          TEXT PRIMARY KEY,
    repo        TEXT NOT NULL,
    scope       TEXT NOT NULL,
    rule        TEXT,
    file        TEXT,
    fingerprint TEXT,
    path        TEXT,
    reason      TEXT NOT NULL,
    expires_on  TEXT,
    created_at  TEXT NOT NULL
);

-- Process-level diagnostics. Unlike `events`, these are not run-scoped: they
-- record backend boots, startup reconciliation, stale-run recovery, and other
-- factory-wide signals that used to exist only in ephemeral container logs.
-- `run_id` is deliberately not a foreign key: a boot record outlives its runs.
CREATE TABLE IF NOT EXISTS system_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    kind       TEXT NOT NULL,
    level      TEXT NOT NULL DEFAULT 'info',
    source     TEXT,
    message    TEXT,
    run_id     TEXT,
    data       TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_system_events_kind_id
    ON system_events (kind, id);

CREATE TABLE IF NOT EXISTS interrupts (
    id          TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    body        TEXT,
    payload     TEXT NOT NULL DEFAULT '{}',
    status      TEXT NOT NULL DEFAULT 'pending',
    response    TEXT,
    created_at  TEXT NOT NULL,
    answered_at TEXT,
    FOREIGN KEY (run_id) REFERENCES runs (id)
);

CREATE INDEX IF NOT EXISTS idx_interrupts_run_status
    ON interrupts (run_id, status);

-- The AI accounts the user signed in to. `login` identifies one sign-in, so a
-- conversation stored under an earlier one is never continued. The credential
-- itself lives in the account's own storage, never here.
CREATE TABLE IF NOT EXISTS accounts (
    name       TEXT PRIMARY KEY,
    login      TEXT NOT NULL,
    usage      TEXT NOT NULL DEFAULT '[]'
);

-- Each agent's models, in the order they are tried.
CREATE TABLE IF NOT EXISTS agent_models (
    agent      TEXT NOT NULL,
    position   INTEGER NOT NULL,
    account    TEXT NOT NULL,
    model      TEXT NOT NULL,
    PRIMARY KEY (agent, position)
);

-- Models whose account refused more work, until when.
CREATE TABLE IF NOT EXISTS model_limits (
    account    TEXT NOT NULL,
    model      TEXT NOT NULL,
    until      TEXT NOT NULL,
    PRIMARY KEY (account, model)
);

CREATE TABLE IF NOT EXISTS factory_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS repo_checks (
    repo       TEXT NOT NULL,
    name       TEXT NOT NULL,
    command    TEXT NOT NULL,
    stage      TEXT NOT NULL DEFAULT 'precommit',
    source     TEXT NOT NULL DEFAULT 'manual',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (repo, name)
);
"""


@asynccontextmanager
async def connect(db_path: Path) -> AsyncIterator[aiosqlite.Connection]:
    conn = await aiosqlite.connect(db_path)
    conn.row_factory = aiosqlite.Row
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA foreign_keys=ON")
    await conn.execute("PRAGMA busy_timeout=5000")
    try:
        yield conn
    finally:
        await conn.close()


async def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with connect(db_path) as conn:
        await conn.executescript(SCHEMA)
        await _migrate(conn)
        await conn.commit()


async def _migrate(conn: aiosqlite.Connection) -> None:
    """Add columns introduced after a database was first created.

    Additive only; destructive migrations belong behind `openfactory migrate`.
    """
    cursor = await conn.execute("PRAGMA table_info(runs)")
    existing = {row["name"] for row in await cursor.fetchall()}
    additions = {
        "base_sha": "TEXT",
        "pr_url": "TEXT",
        "pr_number": "INTEGER",
        "pr_state": "TEXT",
        "merged_sha": "TEXT",
        "cancel_requested": "INTEGER NOT NULL DEFAULT 0",
        # The second workflow (the planner): which graph executes the run.
        "workflow": "TEXT NOT NULL DEFAULT 'implement'",
        # JSON array of issues the plan workflow filed on the work tracker.
        "issue_links": "TEXT",
        # Worker bookkeeping for resuming a cancelled escalation as
        # verification only (rebase + gates, never another agent round).
        "resume_verify": "INTEGER NOT NULL DEFAULT 0",
        "excepted_findings": "INTEGER NOT NULL DEFAULT 0",
        # Step-wise scheduling (ADR 0042).
        "continue_checkpoint": "INTEGER NOT NULL DEFAULT 0",
        "computing_seconds": "REAL NOT NULL DEFAULT 0",
        "scheduling_time": "REAL NOT NULL DEFAULT 0",
    }
    for column, sql_type in additions.items():
        if column not in existing:
            await conn.execute(f"ALTER TABLE runs ADD COLUMN {column} {sql_type}")

    # The optional note the human may attach to an escalation decision;
    # delivered to the orchestrator's next round on Continue.
    cursor = await conn.execute("PRAGMA table_info(interrupts)")
    interrupt_columns = {row["name"] for row in await cursor.fetchall()}
    if "prompt" not in interrupt_columns:
        await conn.execute("ALTER TABLE interrupts ADD COLUMN prompt TEXT")

    await _migrate_models(conn)
    await _split_reviewers(conn)


async def _split_reviewers(conn: aiosqlite.Connection) -> None:
    """Name the two reviewers apart in what an install stored as `reviewer`.

    One reviewer became the implementation reviewer and the plan reviewer. Both
    keep the models chosen for it, and the history of earlier runs stays
    readable. The scan of every event is done once per database.
    """
    cursor = await conn.execute("PRAGMA user_version")
    if (await cursor.fetchone())[0] >= 1:
        return
    await conn.execute(
        "INSERT INTO agent_models (agent, position, account, model) "
        "SELECT 'plan_reviewer', position, account, model FROM agent_models "
        "WHERE agent = 'reviewer' AND NOT EXISTS "
        "(SELECT 1 FROM agent_models WHERE agent = 'plan_reviewer')"
    )
    await conn.execute(
        "UPDATE agent_models SET agent = 'implementation_reviewer' WHERE agent = 'reviewer'"
    )
    # The quotes match only a whole JSON value: inside a text they are escaped.
    for table, column in (("events", "data"), ("interrupts", "payload")):
        for workflow, name in (
            ("implement", "implementation_reviewer"),
            ("plan", "plan_reviewer"),
        ):
            await conn.execute(
                f"UPDATE {table} SET {column} = replace({column}, '\"reviewer\"', ?) "
                f"WHERE instr({column}, '\"reviewer\"') "
                "AND run_id IN (SELECT id FROM runs WHERE workflow = ?)",
                (f'"{name}"', workflow),
            )
    await conn.execute("PRAGMA user_version = 1")


# What each role ran when the operator had not chosen a model, for the release
# that asked for an API key instead of a sign-in.
_OLD_DEFAULTS = {
    "implementer": "claude-opus-5",
    "planner": "claude-haiku-5-5",
    "orchestrator": "claude-haiku-5-5",
    "tester": "claude-opus-5",
    "reviewer": "claude-opus-5",
    "plan_reviewer": "claude-opus-5",
}
_OLD_PROVIDERS = {"opencode-zen": "opencode", "opencode-go": "opencode-go"}


async def _migrate_models(conn: aiosqlite.Connection) -> None:
    """Carry the model choices of an API-key install over to accounts.

    The user signs in once after the upgrade; which model each agent runs
    stays as it was. A custom endpoint has no equivalent, so its choices end.
    """
    cursor = await conn.execute("SELECT name FROM sqlite_master WHERE name = 'agent_settings'")
    if await cursor.fetchone() is None:
        return
    cursor = await conn.execute("SELECT key, value FROM factory_settings")
    settings = {row["key"]: row["value"] for row in await cursor.fetchall()}
    cursor = await conn.execute("SELECT agent, model FROM agent_settings")
    chosen = {row["agent"]: row["model"] for row in await cursor.fetchall()}
    provider = _OLD_PROVIDERS.get(settings.get("model_connector", ""))
    if provider and settings.get("agent_runtime"):
        for agent, default in _OLD_DEFAULTS.items():
            model = chosen.get(agent) or settings.get(f"zen_{agent}_model") or default
            await conn.execute(
                "INSERT OR IGNORE INTO agent_models VALUES (?, 0, 'opencode', ?)",
                (agent, f"{provider}/{model}"),
            )
    await conn.execute(
        "DELETE FROM factory_settings WHERE key LIKE 'zen_%' OR key LIKE 'openai_%' "
        "OR key IN ('model_connector', 'agent_runtime')"
    )
    await conn.execute("DROP TABLE agent_settings")
    await conn.execute("DROP TABLE IF EXISTS gateway_tokens")
