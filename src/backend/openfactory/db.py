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
    created_at            TEXT NOT NULL,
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

CREATE TABLE IF NOT EXISTS agent_settings (
    agent      TEXT PRIMARY KEY,
    model      TEXT,
    updated_at TEXT NOT NULL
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

-- Per-run gateway tokens. The backend's forwarding proxy accepts a request
-- only when the SHA-256 of the presented bearer token has a live row here,
-- and swaps in the real upstream credential server-side, so a sandbox never
-- holds the provider key. `expires_at` NULL means "does not expire" (the
-- shared token used when per-run tokens are disabled).
CREATE TABLE IF NOT EXISTS gateway_tokens (
    token_hash TEXT PRIMARY KEY,
    run_id     TEXT,
    phase      TEXT,
    models     TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_gateway_tokens_expires
    ON gateway_tokens (expires_at);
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

    # The single predefined agent was renamed from "builder" to "implementer".
    # Prefer an existing implementer row if both are present.
    await conn.execute(
        "UPDATE OR IGNORE agent_settings SET agent = 'implementer' WHERE agent = 'builder'"
    )
    await conn.execute("DELETE FROM agent_settings WHERE agent = 'builder'")
