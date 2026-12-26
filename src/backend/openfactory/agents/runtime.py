"""Persistent per-(run, agent) OpenCode sessions.

The session lives on disk, not in memory. Each `send` starts a fresh sandbox
container that mounts a per-instance session directory and continues the same
OpenCode session (`opencode run --session <id>`). The LangGraph state holds
only a small handle (instance id, session id, agent), so
restarts, interrupts, and idle waits are harmless:

- ``open`` creates the instance directory, mints a per-instance gateway key,
  and returns a handle. When the directory already exists (backend restart,
  resumed run) it reattaches instead — same session, same key.
- ``send`` runs one container with the workspace and the session store
  mounted, then classifies the outcome (done / question / failed /
  rate-limited / auth failure with one key re-mint retry).
- ``close`` revokes the key and deletes the agent's instance directory;
  ``close_run`` does the same for every agent instance of the run. The
  graph's final node closes what it checkpointed on success; the runner
  calls the close paths on failure or cancel; the startup reconciler calls
  them for anything left behind.

Layout (backend side), per (run, agent):

    <agents_dir>/<run_id>/<agent>/session   # mounted into sandboxes at
                                          # /opencode-session
    <agents_dir>/<run_id>/<agent>/view      # the role's projected workspace,
                                          # rebuilt per send, mounted at /workspace
    <agents_dir>/<run_id>/<agent>/meta.json  # backend-private, mode 0600, never
                                          # mounted: session id, run id, the agent,
                                          # per-instance key and its expiry

A backend written before the per-agent layout kept one instance per run,
flat under `<agents_dir>/<run_id>/`; those directories are still read,
closed, and reconciled, so an upgrade never leaks a session.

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
    SandboxResult,
)
from ..tokens import GatewayKey, GatewayKeyError, TokenBroker
from .base import AgentHandle, AgentRole, EmitFn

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
    """Backend-private facts about one (run, agent) session instance."""

    run_id: str
    session_id: str
    created_at: datetime
    key: str
    key_alias: str
    key_virtual: bool = True
    key_expires_at: datetime | None = None
    sends: int = 0
    agent: str = AgentRole.IMPLEMENTER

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
            "agent": self.agent,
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
                agent=str(payload.get("agent") or AgentRole.IMPLEMENTER),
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

    def instance_dir(self, instance_id: str, agent: str = AgentRole.IMPLEMENTER) -> Path:
        """The run's instance directory for one agent's session."""
        return self.settings.agents_dir / _safe_dir(instance_id) / _safe_dir(agent)

    def session_dir(self, instance_id: str, agent: str = AgentRole.IMPLEMENTER) -> Path:
        return self.instance_dir(instance_id, agent) / "session"

    def view_dir(self, instance_id: str, agent: str = AgentRole.IMPLEMENTER) -> Path:
        """Where the agent's view of the workspace is materialized per send."""
        return self.instance_dir(instance_id, agent) / "view"

    def _meta_path(self, instance_id: str, agent: str = AgentRole.IMPLEMENTER) -> Path:
        return self.instance_dir(instance_id, agent) / "meta.json"

    # ── lifecycle ────────────────────────────────────────────────────────────

    async def open(
        self,
        run_id: str,
        *,
        emit: EmitFn | None = None,
        agent: str = AgentRole.IMPLEMENTER,
    ) -> AgentHandle:
        """Create the run's session instance for this agent, or reattach.

        A run keeps one instance per agent, so no role ever continues
        another role's conversation: each agent's session, key, and state
        live under the run's directory for that agent alone.
        """
        meta = _InstanceMeta.load(self._meta_path(run_id, agent))
        if meta is not None and meta.session_id:
            if emit is not None:
                await emit(
                    "log",
                    f"Reattached agent session {meta.session_id[:18]}",
                    {"stream": "system", "session_id": meta.session_id, "agent": agent},
                )
            return AgentHandle(
                instance_id=run_id, session_id=meta.session_id, agent=agent
            )

        session = self.session_dir(run_id, agent)
        # Creates the instance directory as a side effect of the parents.
        session.mkdir(parents=True, exist_ok=True)
        self._chown_session_dir(session)

        session_id = f"ses_{uuid.uuid4().hex[:26]}"
        key = await self._mint_key(run_id, agent)
        meta = _InstanceMeta(
            run_id=run_id,
            session_id=session_id,
            created_at=datetime.now(UTC),
            key=key.key,
            key_alias=key.alias,
            key_virtual=key.virtual,
            key_expires_at=key.expires_at,
            agent=agent,
        )
        meta.save(self._meta_path(run_id, agent))
        if emit is not None:
            await emit(
                "log",
                f"Opened agent session {session_id}",
                {"stream": "system", "session_id": session_id, "agent": agent},
            )
        return AgentHandle(instance_id=run_id, session_id=session_id, agent=agent)

    async def send(
        self,
        handle: AgentHandle,
        command: list[str],
        view: Path,
        *,
        run_id: str = "",
        emit: EmitFn | None = None,
        on_line=None,
    ) -> SendOutcome:
        """Run one sandboxed send that continues the session.

        A fresh container is started per send: it mounts the role's view and
        the instance's session store, and carries labels identifying the run and
        instance so the startup reconciler can clean up strays.
        """
        instance_id = handle.instance_id
        agent = handle.agent or AgentRole.IMPLEMENTER
        meta = _InstanceMeta.load(self._meta_path(instance_id, agent))
        if meta is None or not meta.session_id:
            raise AgentRuntimeError(
                f"agent session instance {instance_id!r} for {agent!r} is missing; "
                "the run cannot continue its conversation. Re-run the task to "
                "start a fresh session."
            )

        key = await self._fresh_key(instance_id, meta)
        host_session = self.settings.host_path_for(self.session_dir(instance_id, agent))
        labels = {
            # The run label stays the run id alone: cancel sweeps and stray
            # removal key on it, never on the agent that happened to run.
            "openfactory.run": instance_id,
            "openfactory.instance": instance_id,
            "openfactory.role": "agent",
            "openfactory.agent": agent,
        }
        name = _safe_dir(f"openfactory-job-{instance_id}-{agent}-s{meta.sends + 1}")

        async def attempt() -> SandboxResult:
            return await self.sandbox.run(
                view,
                command,
                run_id=run_id or instance_id,
                on_line=on_line,
                llm_key=key.key,
                labels=labels,
                volumes=[(str(host_session), SESSION_MOUNT)],
                name=name,
                extra_env=SESSION_ENV,
            )

        result = await attempt()
        if result.returncode != 0 and looks_like_auth_failure(result.stdout + result.stderr):
            # The key may have been revoked or expired mid-run; mint a new one
            # and retry the send once.
            if emit is not None:
                await emit(
                    "log",
                    "The session key was rejected; minting a fresh one.",
                    {"stream": "system"},
                )
            key = await self._mint_key(instance_id, agent)
            meta.key = key.key
            meta.key_alias = key.alias
            meta.key_virtual = key.virtual
            meta.key_expires_at = key.expires_at
            meta.save(self._meta_path(instance_id, agent))
            result = await attempt()

        meta.sends += 1
        meta.save(self._meta_path(instance_id, agent))

        rate_limited = result.returncode != 0 and looks_rate_limited(result.stdout + result.stderr)
        return SendOutcome(
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            rate_limited=rate_limited,
            sends=meta.sends,
        )

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        """Revoke the instance key and delete the agent's session state.

        Idempotent: closing an instance that is already gone is a no-op.
        Only the named agent's directory is removed — the run's other
        agents keep their sessions; the run directory itself disappears
        once it holds no instance anymore.
        """
        instance_id = handle.instance_id
        agent = handle.agent or AgentRole.IMPLEMENTER
        meta = _InstanceMeta.load(self._meta_path(instance_id, agent))
        await self._revoke_key(meta)
        instance = self.instance_dir(instance_id, agent)
        if instance.is_dir():
            shutil.rmtree(instance, ignore_errors=True)
        try:
            # A run directory left holding no agent instance is clutter.
            instance.parent.rmdir()
        except OSError:
            pass
        if emit is not None:
            await emit(
                "log",
                f"Closed agent session {handle.session_id[:18]}",
                {"stream": "system", "session_id": handle.session_id, "agent": agent},
            )

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        """Close every agent session of a run. Idempotent.

        The close paths call this after the handles they hold, so a
        session the graph opened but never checkpointed — a crash between
        the two — is still cleaned up, for every agent the run touched. A
        pre-agent-layout instance (one flat directory per run) closes the
        same way: its key is revoked and the directory removed with it.
        """
        run_dir = self.settings.agents_dir / _safe_dir(run_id)
        if not run_dir.is_dir():
            return
        for agent_name, meta_path in _instances_of_run(run_dir):
            meta = _InstanceMeta.load(meta_path)
            try:
                await self._revoke_key(meta)
            except Exception:
                logger.warning(
                    "could not revoke the session key of the %s instance of run %s",
                    agent_name or "flat",
                    run_id,
                    exc_info=True,
                )
        shutil.rmtree(run_dir, ignore_errors=True)
        if emit is not None:
            await emit(
                "log",
                f"Closed the agent sessions of run {run_id}",
                {"stream": "system", "run_id": run_id},
            )

    # ── keys ────────────────────────────────────────────────────────────────

    async def _revoke_key(self, meta: _InstanceMeta | None) -> None:
        """Revoke a stored instance key, if there is one to revoke."""
        if meta is None or not meta.key or not meta.key_virtual:
            return
        await self.keys.revoke(
            GatewayKey(
                key=meta.key,
                alias=meta.key_alias,
                virtual=True,
                expires_at=meta.key_expires_at,
            )
        )

    async def _mint_key(self, instance_id: str, agent: str = AgentRole.IMPLEMENTER) -> GatewayKey:
        # Session tokens cover every agent's stable alias and the switch
        # namespace, so whatever model the operator picks for any agent stays
        # reachable. The phase names the session's agent, so each role's
        # session rides its own gateway alias.
        phase = "session" if agent == AgentRole.IMPLEMENTER else f"session-{agent}"
        try:
            return await self.keys.issue(
                instance_id,
                phase,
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
        key = await self._mint_key(instance_id, meta.agent)
        meta.key = key.key
        meta.key_alias = key.alias
        meta.key_virtual = key.virtual
        meta.key_expires_at = key.expires_at
        meta.save(self._meta_path(instance_id, meta.agent))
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


def _instances_of_run(run_dir: Path) -> list[tuple[str, Path]]:
    """The (agent, meta path) instances a run directory holds.

    A run directory nests one instance per agent — ``<run>/<agent>/``, each
    with its own ``meta.json``. One written before the per-agent layout
    keeps a single flat ``meta.json`` for the whole run; it is still an
    instance, closed as one unit. A directory holding neither (a crash
    left a bare session store behind) holds nothing to revoke — only its
    remains. Per-agent instances come first and the flat one last, so a
    caller closing them in order revokes every key before any wholesale
    removal of the run directory.
    """
    found: list[tuple[str, Path]] = []
    for child in sorted(run_dir.iterdir()):
        if child.is_dir() and (child / "meta.json").is_file():
            found.append((child.name, child / "meta.json"))
    flat = run_dir / "meta.json"
    if flat.is_file():
        found.append(("", flat))
    return found


# ── startup reconciliation ───────────────────────────────────────────────────
#
# The worker executes one run at a time and has not started yet when the
# reconciler runs, so: every per-run container is a stray from a crash, and
# every instance directory whose run can no longer resume is an orphan.


async def reconcile_instances(settings: Settings, store) -> list[str]:
    """Remove stray containers and close orphaned session instances.

    Keeps every agent instance of runs that can still resume (`queued`,
    `needs_input`); everything else is closed (key revoked, directory
    deleted). Returns the closed instance ids — the run, plus the agent
    for per-agent instances.
    """
    return list((await reconcile_instances_detailed(settings, store))["closed"])


async def reconcile_instances_detailed(settings: Settings, store) -> dict[str, Any]:
    """Reconcile as above, with counts for the startup diagnostic record.

    The returned dict has ``closed`` (instance ids — the run, plus the
    agent for per-agent instances), ``stray_containers_removed`` (count),
    and ``gate_copies_removed`` (count). Cleanup behaviour is unchanged;
    this only exposes what the existing code already determines.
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
    for run_dir in sorted(path for path in agents_dir.iterdir() if path.is_dir()):
        # A directory holding no readable instance is still an orphan: a
        # crash left a bare session store behind. Close it as one unit with
        # no key to revoke — the flat shape with no meta.
        instances = _instances_of_run(run_dir) or [("", run_dir / "meta.json")]
        for agent_name, meta_path in instances:
            meta = _InstanceMeta.load(meta_path)
            run_id = meta.run_id if meta and meta.run_id else run_dir.name
            run = await store.get_run(run_id)
            if run is not None and run.status in keep:
                continue
            label = f"{run_dir.name}/{agent_name}" if agent_name else run_dir.name
            try:
                if agent_name:
                    await runtime.close(
                        AgentHandle(
                            instance_id=run_dir.name,
                            session_id=meta.session_id if meta else "",
                            agent=agent_name,
                        )
                    )
                    # A run directory left holding no agent instance is clutter.
                    try:
                        run_dir.rmdir()
                    except OSError:
                        pass
                else:
                    # A flat instance (or bare remains): close it as one
                    # unit — the whole run directory when the flat meta is
                    # all it holds; when per-agent instances sit beside it
                    # (a state no backend writes, only corruption), the
                    # stray flat meta alone goes, never their sessions.
                    await runtime._revoke_key(meta)
                    if len(instances) > 1:
                        meta_path.unlink(missing_ok=True)
                    else:
                        shutil.rmtree(run_dir, ignore_errors=True)
            except Exception:
                logger.warning(
                    "could not close orphaned agent instance %s",
                    label,
                    exc_info=True,
                )
            closed.append(label)
    if closed:
        logger.warning("reconciled orphaned agent instances: %s", ", ".join(closed))
    return {
        "closed": closed,
        "stray_containers_removed": stray,
        "gate_copies_removed": gate_copies,
    }


async def _remove_stray_containers(settings: Settings) -> int:  # noqa: ARG001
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
