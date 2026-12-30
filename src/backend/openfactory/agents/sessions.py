"""Where a run's conversations live, and their cleanup.

Per run and agent, below ``<agents_dir>/<run>/<agent>/``:

- ``session.json`` — which conversation the agent is in, and on what model.
- ``view/`` — the role's workspace, rebuilt per round.
- ``config/`` — the harness's configuration, rebuilt per round.
- ``conversation/`` — the conversation itself, for a harness that can keep it
  apart from the login; others keep it in the account's storage.

Everything is on disk, so a run continues after a restart or a long pause.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..checks import sweep_gate_copies
from ..config import Settings
from ..harnesses import HARNESSES
from ..models import ModelChoice, RunStatus
from ..sandbox import SandboxError
from ..sandbox.docker import RUN_LABEL
from .base import AgentRole

if TYPE_CHECKING:
    from ..accounts import Accounts
    from ..store import Store

logger = logging.getLogger(__name__)


@dataclass
class Session:
    """One conversation: an agent, on one model, under one sign-in."""

    account: str
    model: str
    login: str
    # What the program calls it; empty until its first output says so.
    id: str = ""

    def continues(self, choice: ModelChoice, login: str) -> bool:
        return (self.account, self.model, self.login) == (choice.account, choice.model, login)


class Sessions:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def run_dir(self, run_id: str) -> Path:
        return self.settings.agents_dir / re.sub(r"[^a-zA-Z0-9_.-]", "-", run_id)[:80]

    def agent_dir(self, run_id: str, agent: str) -> Path:
        return self.run_dir(run_id) / str(agent)

    def store_dir(self, run_id: str, agent: str) -> Path:
        """The conversation's own directory, writable for the sandbox user."""
        directory = self.agent_dir(run_id, agent) / "conversation"
        directory.mkdir(parents=True, exist_ok=True)
        if os.geteuid() == 0:
            os.chown(directory, self.settings.sandbox_uid, self.settings.sandbox_gid)
        return directory

    def load(self, run_id: str, agent: str) -> Session | None:
        try:
            body = (self.agent_dir(run_id, agent) / "session.json").read_text(encoding="utf-8")
            return Session(**json.loads(body))
        except FileNotFoundError:
            return None
        except (ValueError, TypeError):
            logger.warning("the session record of %s/%s is unreadable", run_id, agent)
            return None

    def save(self, run_id: str, agent: str, session: Session) -> None:
        directory = self.agent_dir(run_id, agent)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "session.json").write_text(json.dumps(asdict(session)), encoding="utf-8")

    async def forget(self, accounts: Accounts, run_id: str, agent: str, session: Session) -> None:
        """Delete one conversation, wherever its harness keeps it."""
        (self.agent_dir(run_id, agent) / "session.json").unlink(missing_ok=True)
        shutil.rmtree(self.agent_dir(run_id, agent) / "conversation", ignore_errors=True)
        command = HARNESSES[session.account].forget_command(session.id)
        logins = await accounts.store.get_logins()
        if command is None or logins.get(session.account) != session.login:
            return  # a conversation of an earlier sign-in went with its storage
        try:
            await accounts.run(HARNESSES[session.account], command)
        except SandboxError as exc:
            logger.warning("could not delete a finished conversation: %s", exc)


async def close_run(accounts: Accounts, sessions: Sessions, run_id: str) -> None:
    """Delete every conversation and working copy of a run. Idempotent."""
    for agent in AgentRole:
        if session := sessions.load(run_id, agent):
            await sessions.forget(accounts, run_id, agent, session)
    shutil.rmtree(sessions.run_dir(run_id), ignore_errors=True)


# ── startup reconciliation ───────────────────────────────────────────────────
#
# The worker executes one run at a time and has not started yet when this runs,
# so every per-run container is a stray from a crash, and every directory whose
# run can no longer continue is an orphan.


async def reconcile(accounts: Accounts) -> dict[str, object]:
    """Remove what a crash left behind; report it for the diagnostic record."""
    settings, store = accounts.settings, accounts.store
    report: dict[str, object] = {
        "closed_runs": [],
        "stray_containers_removed": 0,
        "gate_copies_removed": 0,
    }
    if not settings.testing:
        report["stray_containers_removed"] = await _remove_stray_containers()
        report["gate_copies_removed"] = sweep_gate_copies(settings)
    if not settings.agents_dir.is_dir():
        return report
    report["closed_runs"] = await _close_finished(accounts, store)
    return report


async def _close_finished(accounts: Accounts, store: Store) -> list[str]:
    closed = []
    sessions = Sessions(accounts.settings)
    for directory in sorted(accounts.settings.agents_dir.iterdir()):
        run = await store.get_run(directory.name)
        if run is not None and run.status in (RunStatus.QUEUED, RunStatus.NEEDS_INPUT):
            continue
        await close_run(accounts, sessions, directory.name)
        closed.append(directory.name)
    if closed:
        logger.warning("removed the conversations of finished runs: %s", ", ".join(closed))
    return closed


async def _remove_stray_containers() -> int:
    """Remove per-run containers a crash left behind; return how many.

    Only containers with the run label: the Compose services share the
    managed label, and sweeping by that would remove this very backend.
    """
    docker = shutil.which("docker")
    if docker is None:
        return 0
    try:
        listing = await asyncio.create_subprocess_exec(
            docker, "ps", "-aq", "--filter", f"label={RUN_LABEL}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )  # fmt: skip
        ids = (await listing.communicate())[0].decode().split()
        if ids:
            removal = await asyncio.create_subprocess_exec(
                docker, "rm", "-f", *ids,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )  # fmt: skip
            await removal.wait()
            logger.warning("removed %d stray sandbox container(s)", len(ids))
        return len(ids)
    except OSError:
        logger.warning("could not sweep stray sandbox containers", exc_info=True)
        return 0
