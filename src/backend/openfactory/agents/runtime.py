"""Persistent per-run OpenCode sessions.

The session lives on disk, not in memory. Each `send` starts a fresh sandbox
container that mounts a per-instance session directory and continues the same
OpenCode session (`opencode run --session <id>`). The LangGraph state holds
only a small handle (instance id, session id, fix attempts), so restarts,
interrupts, and idle waits are harmless:

- ``open`` creates the instance directory, mints a per-instance gateway key,
  and returns a handle. When the directory already exists (backend restart,
  resumed run) it reattaches instead — same session, same key.
- ``send`` runs one container with the workspace and the session store
  mounted, then classifies the outcome (done / question / failed /
  rate-limited / auth failure with one key re-mint retry).
- ``close`` revokes the key and deletes the instance directory. The graph's
  final node calls it on success; the runner calls it on failure or cancel;
  the startup reconciler calls it for anything left behind.

Layout (backend side), per instance:

    <agents_dir>/<instance_id>/session    # mounted into sandboxes at
                                          # /home/agent/.local/share/opencode
    <agents_dir>/<instance_id>/meta.json  # backend-private, mode 0600, never
                                          # mounted: session id, run id, the
                                          # per-instance key and its expiry

`meta.json` keeps the token value so the run can reattach after a backend
restart; the TTL bounds the blast radius if the file leaks.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ..checks import sweep_gate_copies
from ..config import Settings
from ..connectors.models import KEY_MODELS
from ..models import RunStatus
from ..sandbox.docker import (
    RUN_LABEL,
    DockerSandbox,
    SandboxError,
    SandboxResult,
)
from ..tokens import GatewayKey, GatewayKeyError, TokenBroker
from .base import AgentHandle, EmitFn

logger = logging.getLogger(__name__)

# Where the sandbox expects OpenCode's session store. Mounted at a top-level
# container path (NOT under $HOME/.local/share/opencode): Docker pre-creates
# bind-mount targets as root, which would leave ~/.local root-owned and break
# OpenCode's own ~/.local/state writes inside the container. XDG_DATA_HOME
# points OpenCode at the mount instead (verified against OpenCode v2.5.1).
SESSION_MOUNT = "/opencode-session"
SESSION_ENV = {"XDG_DATA_HOME": SESSION_MOUNT}

_AUTH_MARKERS = (
    "401",
    "authenticationerror",
    "invalid credential",
    "invalid_api_key",
    "unauthorized",
    "permission denied for model",
)
_RATE_LIMIT_MARKERS = (
    "429",
    "rate limit",
    "rate_limit",
    "ratelimit",
    "quota",
    "resource has been exhausted",
    "overloaded",
)
# Re-mint the token slightly before the gateway proxy would reject it.
_KEY_EXPIRY_MARGIN = timedelta(minutes=5)


class AgentRuntimeError(RuntimeError):
    pass


def looks_rate_limited(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _RATE_LIMIT_MARKERS)


def looks_like_auth_failure(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _AUTH_MARKERS) and not looks_rate_limited(text)


@dataclass
class _InstanceMeta:
    """Backend-private facts about a persistent session instance."""

    run_id: str
    session_id: str
    created_at: datetime
    key: str
    key_alias: str
    key_virtual: bool = True
    key_expires_at: datetime | None = None
    sends: int = 0

    def save(self, path: Path) -> None:
        payload = {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "created_at": self.created_at.isoformat(),
            "key": self.key,
            "key_alias": self.key_alias,
            "key_virtual": self.key_virtual,
            "key_expires_at": self.key_expires_at.isoformat()
            if self.key_expires_at
            else None,
            "sends": self.sends,
        }
        path.write_text(json.dumps(payload), encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass

    @classmethod
    def load(cls, path: Path) -> _InstanceMeta | None:
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None

        def _dt(value: object) -> datetime | None:
            if not isinstance(value, str) or not value:
                return None
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                return None
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

        try:
            created = _dt(payload.get("created_at")) or datetime.now(UTC)
            expires = _dt(payload.get("key_expires_at"))
            return cls(
                run_id=str(payload.get("run_id") or ""),
                session_id=str(payload.get("session_id") or ""),
                created_at=created,
                key=str(payload.get("key") or ""),
                key_alias=str(payload.get("key_alias") or ""),
                key_virtual=bool(payload.get("key_virtual", True)),
                key_expires_at=expires,
                sends=int(payload.get("sends") or 0),
            )
        except (TypeError, ValueError):
            return None


@dataclass
class SendOutcome:
    """What one sandboxed send actually did, before prompt-level parsing."""

    returncode: int
    stdout: str
    stderr: str
    rate_limited: bool = False
    sends: int = 0


class AgentRuntime:
    """open / send / close for persistent OpenCode sessions."""

    def __init__(
        self,
        settings: Settings,
        *,
        store=None,
        keys: TokenBroker | None = None,
        sandbox: DockerSandbox | None = None,
    ) -> None:
        self.settings = settings
        self.keys = keys or TokenBroker(settings, store)
        self.sandbox = sandbox or DockerSandbox(settings)

    # ── paths ────────────────────────────────────────────────────────────────

    def instance_dir(self, instance_id: str) -> Path:
        return self.settings.agents_dir / _safe_dir(instance_id)

    def session_dir(self, instance_id: str) -> Path:
        return self.instance_dir(instance_id) / "session"

    def _meta_path(self, instance_id: str) -> Path:
        return self.instance_dir(instance_id) / "meta.json"

    # ── lifecycle ────────────────────────────────────────────────────────────

    async def open(self, run_id: str, *, emit: EmitFn | None = None) -> AgentHandle:
        """Create the run's session instance, or reattach to an existing one."""
        meta = _InstanceMeta.load(self._meta_path(run_id))
        if meta is not None and meta.session_id:
            if emit is not None:
                await emit(
                    "log",
                    f"Reattached agent session {meta.session_id[:18]}",
                    {"stream": "system", "session_id": meta.session_id},
                )
            return AgentHandle(instance_id=run_id, session_id=meta.session_id)

        session = self.session_dir(run_id)
        # Creates the instance directory as a side effect of the parents.
        session.mkdir(parents=True, exist_ok=True)
        self._chown_session_dir(session)

        session_id = f"ses_{uuid.uuid4().hex[:26]}"
        key = await self._mint_key(run_id)
        meta = _InstanceMeta(
            run_id=run_id,
            session_id=session_id,
            created_at=datetime.now(UTC),
            key=key.key,
            key_alias=key.alias,
            key_virtual=key.virtual,
            key_expires_at=key.expires_at,
        )
        meta.save(self._meta_path(run_id))
        if emit is not None:
            await emit(
                "log",
                f"Opened agent session {session_id}",
                {"stream": "system", "session_id": session_id},
            )
        return AgentHandle(instance_id=run_id, session_id=session_id)

    async def send(
        self,
        handle: AgentHandle,
        command: list[str],
        workspace: Path,
        *,
        run_id: str = "",
        emit: EmitFn | None = None,
        on_line=None,
    ) -> SendOutcome:
        """Run one sandboxed send that continues the session.

        A fresh container is started per send: it mounts the workspace and the
        instance's session store, and carries labels identifying the run and
        instance so the startup reconciler can clean up strays.
        """
        instance_id = handle.instance_id
        meta = _InstanceMeta.load(self._meta_path(instance_id))
        if meta is None or not meta.session_id:
            raise AgentRuntimeError(
                f"agent session instance {instance_id!r} is missing; the run "
                "cannot continue its conversation. Re-run the task to start a "
                "fresh session."
            )

        key = await self._fresh_key(instance_id, meta)
        host_session = self.settings.host_agent_dir_for(
            self.session_dir(instance_id)
        )
        labels = {
            "openfactory.run": instance_id,
            "openfactory.instance": instance_id,
            "openfactory.role": "agent",
        }
        name = _safe_dir(f"openfactory-job-{instance_id}-s{meta.sends + 1}")

        async def attempt() -> SandboxResult:
            return await self.sandbox.run(
                workspace,
                command,
                run_id=run_id or instance_id,
                on_line=on_line,
                llm_key=key.key,
                labels=labels,
                volumes=[(str(host_session), SESSION_MOUNT)],
                name=name,
                extra_env=SESSION_ENV,
            )

        try:
            result = await attempt()
        except SandboxError:
            raise
        if result.returncode != 0 and looks_like_auth_failure(result.stdout + result.stderr):
            # The key may have been revoked or expired mid-run; mint a new one
            # and retry the send once.
            if emit is not None:
                await emit(
                    "log",
                    "The session key was rejected; minting a fresh one.",
                    {"stream": "system"},
                )
            key = await self._mint_key(instance_id)
            meta.key = key.key
            meta.key_alias = key.alias
            meta.key_virtual = key.virtual
            meta.key_expires_at = key.expires_at
            meta.save(self._meta_path(instance_id))
            result = await attempt()

        meta.sends += 1
        meta.save(self._meta_path(instance_id))

        rate_limited = result.returncode != 0 and looks_rate_limited(result.stdout + result.stderr)
        return SendOutcome(
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            rate_limited=rate_limited,
            sends=meta.sends,
        )

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        """Revoke the instance key and delete the session state. Idempotent."""
        instance_id = handle.instance_id
        meta = _InstanceMeta.load(self._meta_path(instance_id))
        if meta is not None and meta.key and meta.key_virtual:
            await self.keys.revoke(
                GatewayKey(
                    key=meta.key,
                    alias=meta.key_alias,
                    virtual=True,
                    expires_at=meta.key_expires_at,
                )
            )
        instance = self.instance_dir(instance_id)
        if instance.is_dir():
            shutil.rmtree(instance, ignore_errors=True)
        if emit is not None:
            await emit(
                "log",
                f"Closed agent session {handle.session_id[:18]}",
                {"stream": "system", "session_id": handle.session_id},
            )

    # ── keys ────────────────────────────────────────────────────────────────

    async def _mint_key(self, instance_id: str) -> GatewayKey:
        # Session tokens cover every agent's stable alias and the switch
        # namespace, so whatever model the operator picks for any agent stays
        # reachable.
        try:
            return await self.keys.issue(
                instance_id,
                "session",
                duration=self.settings.agent_key_ttl,
                models=list(KEY_MODELS),
            )
        except GatewayKeyError as exc:
            raise AgentRuntimeError(str(exc)) from exc

    async def _fresh_key(self, instance_id: str, meta: _InstanceMeta) -> GatewayKey:
        """Return a usable token, re-minting when the stored one is expiring.

        An unknown expiry keeps the stored token: minting per send would
        defeat the per-instance lifetime, and an actually expired token is
        caught by the auth-retry in ``send``.
        """
        expires = meta.key_expires_at
        if meta.key and (expires is None or expires - _KEY_EXPIRY_MARGIN > datetime.now(UTC)):
            return GatewayKey(
                key=meta.key,
                alias=meta.key_alias,
                virtual=meta.key_virtual,
                expires_at=expires,
            )
        key = await self._mint_key(instance_id)
        meta.key = key.key
        meta.key_alias = key.alias
        meta.key_virtual = key.virtual
        meta.key_expires_at = key.expires_at
        meta.save(self._meta_path(instance_id))
        return key

    def _chown_session_dir(self, session: Path) -> None:
        """Hand the session store to the sandbox user (root-run backends)."""
        uid, gid = self.settings.sandbox_uid, self.settings.sandbox_gid
        try:
            os.chown(session, uid, gid)
            os.chmod(session, 0o775)
        except OSError:
            return


def _safe_dir(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "-", value)[:80]


# ── startup reconciliation ───────────────────────────────────────────────────
#
# The worker executes one run at a time and has not started yet when the
# reconciler runs, so: every per-run container is a stray from a crash, and
# every instance directory whose run can no longer resume is an orphan.


async def reconcile_instances(settings: Settings, store) -> list[str]:
    """Remove stray containers and close orphaned session instances.

    Keeps instances of runs that can still resume (`queued`, `needs_input`);
    everything else is closed (key revoked, directory deleted). Returns the
    closed instance ids.
    """
    return list((await reconcile_instances_detailed(settings, store))["closed"])


async def reconcile_instances_detailed(settings: Settings, store) -> dict[str, Any]:
    """Reconcile as above, with counts for the startup diagnostic record.

    The returned dict has ``closed`` (instance ids),
    ``stray_containers_removed`` (count), and ``gate_copies_removed`` (count).
    Cleanup behaviour is unchanged; this only exposes what the existing code
    already determines.
    """
    closed: list[str] = []
    stray = 0 if settings.testing else await _remove_stray_containers(settings)
    gate_copies = 0 if settings.testing else sweep_gate_copies(settings)

    runtime = AgentRuntime(settings, store=store)
    agents_dir = settings.agents_dir
    if not agents_dir.is_dir():
        return {
            "closed": closed,
            "stray_containers_removed": stray,
            "gate_copies_removed": gate_copies,
        }

    keep = {RunStatus.QUEUED, RunStatus.NEEDS_INPUT}
    for instance in sorted(path for path in agents_dir.iterdir() if path.is_dir()):
        meta = _InstanceMeta.load(instance / "meta.json")
        run_id = meta.run_id if meta and meta.run_id else instance.name
        run = await store.get_run(run_id)
        if run is not None and run.status in keep:
            continue
        handle = AgentHandle(
            instance_id=instance.name,
            session_id=meta.session_id if meta else "",
        )
        try:
            await runtime.close(handle)
        except Exception:  # noqa: BLE001 - never block startup on cleanup
            logger.warning(
                "could not close orphaned agent instance %s",
                instance.name,
                exc_info=True,
            )
        closed.append(instance.name)
    if closed:
        logger.warning("reconciled orphaned agent instances: %s", ", ".join(closed))
    return {
        "closed": closed,
        "stray_containers_removed": stray,
        "gate_copies_removed": gate_copies,
    }


async def _remove_stray_containers(settings: Settings) -> int:
    """Sweep per-run containers left behind by a crash; return the count removed.

    Only containers carrying the run label are removed: agent sandboxes and
    gate containers always do, while the Compose services share the managed
    label — sweeping by that alone would remove the stack itself (including
    the backend running this code).
    """
    docker = shutil.which("docker")
    if docker is None:
        return 0
    try:
        listing = await asyncio.create_subprocess_exec(
            docker,
            "ps",
            "-aq",
            "--filter",
            f"label={RUN_LABEL}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await listing.communicate()
        ids = [
            line.strip() for line in stdout.decode(errors="replace").splitlines() if line.strip()
        ]
        for container_id in ids:
            removal = await asyncio.create_subprocess_exec(
                docker,
                "rm",
                "-f",
                container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await removal.wait()
        if ids:
            logger.warning("removed %d stray sandbox container(s)", len(ids))
        return len(ids)
    except OSError:
        logger.warning("could not sweep stray sandbox containers", exc_info=True)
        return 0
