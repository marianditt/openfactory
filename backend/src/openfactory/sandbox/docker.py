"""Docker invocation for the per-job sandbox."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from ..config import Settings

logger = logging.getLogger(__name__)


class SandboxError(RuntimeError):
    pass


@dataclass
class SandboxResult:
    returncode: int
    stdout: str
    stderr: str
    command: list[str]


# Every container the backend launches carries this label so a startup
# reconciler can find and remove strays after a crash (`docker rm -f`).
MANAGED_LABEL = "openfactory.managed"
# Every sandbox container also carries its run id, so a cancelled run can be
# swept clean even if its container escaped the in-flight cancellation.
RUN_LABEL = "openfactory.run"

# How much the output pump reads per syscall. Small enough to stream as data
# arrives; the pump splits lines itself, so a line may be any length.
_READ_CHUNK = 64 * 1024


async def _pump_stream(
    stream: asyncio.StreamReader | None,
    sink: list[str],
    on_line: Callable[[str], Awaitable[None]] | None,
) -> None:
    """Sink a subprocess stream line by line without a line-length limit.

    ``StreamReader.readline`` raises once a single line crosses the stream
    limit (64 KiB by default) — and a sandboxed agent emits NDJSON events
    where one line can carry a whole file. Reading fixed chunks and splitting
    on our own buffer keeps arbitrarily long lines flowing; each forwarded
    line keeps its trailing newline in ``sink`` and arrives without it via
    ``on_line``.
    """
    assert stream is not None
    pending = b""
    while True:
        chunk = await stream.read(_READ_CHUNK)
        if not chunk:
            break
        pending += chunk
        while True:
            raw, separator, rest = pending.partition(b"\n")
            if not separator:
                # `partition` tails are empty without a separator; keep
                # `pending` intact until a line is actually complete.
                break
            pending = rest
            line = raw.decode(errors="replace") + "\n"
            sink.append(line)
            if on_line is not None:
                await on_line(line.rstrip("\n"))
    if pending:
        line = pending.decode(errors="replace") + "\n"
        sink.append(line)
        if on_line is not None:
            await on_line(line.rstrip("\n"))


def _safe_name(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_.-]", "-", value)[:60]


def _image_missing(stderr: str) -> bool:
    """True when `docker run` failed because its local image was pruned."""
    lowered = stderr.lower()
    return (
        "unable to find image" in lowered
        or "pull access denied" in lowered
        or "repository does not exist" in lowered
    )


class DockerSandbox:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _binary(self) -> str:
        docker = shutil.which("docker")
        if docker is None:
            raise SandboxError(
                "docker was not found. OpenFactory needs Docker to run the "
                "sandboxed OpenCode agent. For local development without Docker, "
                "enable the test factory with OPENFACTORY_TESTING=1."
            )
        return docker

    def build_command(
        self,
        host_workspace: Path,
        command: list[str],
        *,
        name: str,
        llm_key: str | None = None,
        labels: dict[str, str] | None = None,
        volumes: list[tuple[str, str]] = (),
        extra_env: dict[str, str] | None = None,
    ) -> list[str]:
        """Assemble a hardened `docker run` invocation.

        `volumes` are extra `(host_path, container_path)` bind mounts such as
        the per-instance OpenCode session directory; `labels` mark the
        container for the startup reconciler (`MANAGED_LABEL` is always set);
        `extra_env` sets plain environment variables (the LLM key keeps its
        valueless `--env` forwarding so it never appears in argv).
        """
        uid = self.settings.sandbox_uid
        gid = self.settings.sandbox_gid
        argv = [
            self._binary(),
            "run",
            "--rm",
            "--init",
            "--name",
            name,
        ]
        for key, value in {MANAGED_LABEL: "true", **(labels or {})}.items():
            argv.extend(["--label", f"{key}={value}"])
        argv += [
            "--network",
            self.settings.sandbox_network,
            # Lets the sandbox reach a backend running on the host through
            # host.docker.internal; Compose deployments use container DNS.
            "--add-host",
            "host.docker.internal:host-gateway",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=256m,mode=1777",
            "--tmpfs",
            "/run:rw,noexec,nosuid,size=64m,mode=755",
            "--tmpfs",
            "/home/agent:rw,noexec,nosuid,size=256m,mode=1777",
            "--volume",
            f"{host_workspace}:/workspace",
        ]
        for host_path, target in volumes:
            argv.extend(["--volume", f"{host_path}:{target}"])
        argv += [
            "--workdir",
            "/workspace",
            "--user",
            f"{uid}:{gid}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--ipc",
            "private",
            "--pids-limit",
            "256",
            "--memory",
            "2g",
            "--memory-swap",
            "2g",
            "--cpus",
            "2",
            "--ulimit",
            "nofile=1024:2048",
            "--env",
            "HOME=/home/agent",
        ]
        if llm_key:
            # `-e NAME` (without a value) forwards the docker CLI's environment,
            # keeping the key out of the process argument list.
            argv.extend(["--env", "OPENFACTORY_LLM_KEY"])
        for key, value in (extra_env or {}).items():
            argv.extend(["--env", f"{key}={value}"])
        argv.extend([self.settings.sandbox_image, *command])
        return argv

    def _chown_tree(self, workspace: Path) -> None:
        """When the backend runs as root, hand the workspace to the sandbox user."""
        uid, gid = self.settings.sandbox_uid, self.settings.sandbox_gid
        try:
            os.chown(workspace, uid, gid)
            os.chmod(workspace, 0o775)
        except OSError:
            return
        for path in workspace.rglob("*"):
            try:
                os.chown(path, uid, gid, follow_symlinks=False)
            except OSError:
                continue

    async def _force_remove(self, name: str) -> None:
        """Stop and remove a sandbox container. Best effort; never raises."""
        try:
            cleanup = await asyncio.create_subprocess_exec(
                self._binary(),
                "rm",
                "-f",
                name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(cleanup.wait(), timeout=30)
        except (OSError, TimeoutError, SandboxError):
            # The startup reconciler sweeps anything left behind.
            logger.warning("could not force-remove the sandbox container %s", name)

    async def _terminate(self, process, name: str) -> None:
        """Kill the docker client and force-remove the container it drove.

        Killing the client does not stop the container, so the explicit
        `docker rm -f` is what actually ends the job. The caller shields this
        so a repeated cancellation cannot leave a sandbox running.
        """
        if process.returncode is None:
            process.kill()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except TimeoutError:
                pass
        await self._force_remove(name)

    async def _execute(
        self,
        argv: list[str],
        env: dict[str, str],
        name: str,
        on_line,
    ) -> SandboxResult:
        """Start one sandbox container and stream it to completion."""
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )

        stdout_parts: list[str] = []
        stderr_parts: list[str] = []

        try:
            await asyncio.wait_for(
                asyncio.gather(
                    _pump_stream(process.stdout, stdout_parts, on_line),
                    _pump_stream(process.stderr, stderr_parts, None),
                    process.wait(),
                ),
                timeout=self.settings.sandbox_timeout,
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            await self._force_remove(name)
            raise SandboxError(
                f"job exceeded the {self.settings.sandbox_timeout}s sandbox timeout"
            ) from None
        except asyncio.CancelledError:
            # The caller stopped waiting — a user cancellation or a backend
            # shutdown. No sandbox may outlive the run it belongs to, so stop
            # the container too, then let the cancellation propagate.
            await asyncio.shield(self._terminate(process, name))
            raise

        return SandboxResult(
            returncode=process.returncode or 0,
            stdout="".join(stdout_parts),
            stderr="".join(stderr_parts),
            command=argv,
        )

    def _sandbox_context(self) -> Path | None:
        """Locate the sandbox Dockerfile in the checkout mounted into the backend.

        Compose mounts the factory directory (not necessarily the checkout) at
        `OPENFACTORY_PROJECT_DIR`, so look both at its root and one level down
        for the usual `openfactory/docker/sandbox` layout.
        """
        candidates: list[Path] = []
        if self.settings.sandbox_build_context is not None:
            candidates.append(self.settings.sandbox_build_context)
        project = self.settings.project_dir
        for base in (project, *project.parents):
            candidates.extend(
                [base / "docker" / "sandbox", base / "openfactory" / "docker" / "sandbox"]
            )
        for context in candidates:
            if (context / "Dockerfile").is_file():
                return context
        return None

    async def _rebuild_image(self) -> None:
        """Rebuild the local sandbox image from the mounted checkout.

        `openfactory reset` prunes this image while the Compose stack can remain
        up, so a later run would otherwise fail with Docker trying to pull a
        purely local tag. The checkout is mounted read-only into the backend at
        the same host path, which gives the Docker daemon a valid build context.
        """
        image = self.settings.sandbox_image
        context = self._sandbox_context()
        if context is None:
            raise SandboxError(
                f"sandbox image {image} is missing and no Dockerfile was found under "
                f"{self.settings.project_dir}. Run `openfactory up` from the "
                "OpenFactory checkout to rebuild it."
            )
        logger.info("rebuilding sandbox image %s from %s", image, context)
        build = await asyncio.create_subprocess_exec(
            self._binary(),
            "build",
            "-t",
            image,
            str(context),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await build.communicate()
        except asyncio.CancelledError:
            if build.returncode is None:
                build.kill()
                await build.wait()
            raise
        if build.returncode != 0:
            detail = (stderr or stdout).decode(errors="replace").strip()
            raise SandboxError(f"could not rebuild sandbox image {image}: {detail[-2000:]}")

    async def run(
        self,
        workspace: Path,
        command: list[str],
        *,
        run_id: str,
        on_line=None,
        llm_key: str | None = None,
        labels: dict[str, str] | None = None,
        volumes: list[tuple[str, str]] = (),
        name: str | None = None,
        extra_env: dict[str, str] | None = None,
    ) -> SandboxResult:
        if os.geteuid() == 0:
            self._chown_tree(workspace)
        host_workspace = self.settings.host_workspace_for(workspace)
        # One run now performs several sends and gate rounds; a short unique
        # suffix keeps container names collision-free across them.
        name = name or _safe_name(f"openfactory-job-{run_id}-{uuid.uuid4().hex[:8]}")
        # The run label is always the true run id, so every container stays
        # attributable to its run for the cancel sweep; caller labels ride along.
        labels = {**(labels or {}), RUN_LABEL: run_id}
        argv = self.build_command(
            host_workspace,
            command,
            name=name,
            llm_key=llm_key,
            labels=labels,
            volumes=volumes,
            extra_env=extra_env,
        )
        env = dict(os.environ)
        if llm_key:
            env["OPENFACTORY_LLM_KEY"] = llm_key

        result = await self._execute(argv, env, name, on_line)
        if result.returncode == 125 and _image_missing(result.stderr):
            # The image is local-only: Docker's pull error is a symptom, not a
            # real registry problem. Rebuild once from the checkout and retry.
            await self._rebuild_image()
            result = await self._execute(argv, env, name, on_line)
        return result


async def remove_run_containers(settings: Settings, run_id: str) -> int:
    """Force-remove every sandbox container belonging to one run.

    A backstop on the cancel path: cancelling the in-flight send normally
    stops its own container, but if the cancellation raced the container's
    start — or was absorbed somewhere along the way out of the graph — this
    makes sure nothing keeps burning after the run is cancelled. Returns how
    many containers were removed. Best effort; never raises.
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
            f"label={RUN_LABEL}={run_id}",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(listing.communicate(), timeout=30)
    except (OSError, TimeoutError):
        logger.warning("could not list the sandbox containers for run %s", run_id)
        return 0
    ids = [line.strip() for line in stdout.decode(errors="replace").splitlines() if line.strip()]
    for container_id in ids:
        try:
            removal = await asyncio.create_subprocess_exec(
                docker,
                "rm",
                "-f",
                container_id,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(removal.wait(), timeout=30)
        except (OSError, TimeoutError):
            logger.warning(
                "could not remove the sandbox container %s for run %s",
                container_id,
                run_id,
            )
    if ids:
        logger.warning("removed %d leftover sandbox container(s) for run %s", len(ids), run_id)
    return len(ids)
