"""Docker invocation for the per-job sandbox."""

from __future__ import annotations

import asyncio
import codecs
import logging
import os
import re
import shutil
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from ..config import Settings

logger = logging.getLogger(__name__)


class SandboxError(RuntimeError):
    pass


class SandboxTimeout(SandboxError):
    """The command ran longer than its container may live."""

    def __init__(self, message: str, output: str = "") -> None:
        super().__init__(message)
        # What the command had written until then.
        self.output = output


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

# How much output of a project's command is kept, in characters. Only a command
# that never stops writing gets there, and it must not fill the memory.
CHECK_OUTPUT_LIMIT = 20_000_000


@dataclass(frozen=True)
class Bounds:
    """What one container may use up before it is stopped or cut."""

    seconds: int
    output: int | None = None


class Transcript:
    """One output stream. Past ``limit``, its beginning and its end are kept."""

    def __init__(self, limit: int | None = None) -> None:
        self._limit = limit
        self._half = (limit or 0) // 2
        self._head: list[str] = []
        self._head_size = 0
        self._tail: deque[str] = deque()
        self._tail_size = 0
        self._dropped = 0

    def append(self, text: str) -> None:
        if self._limit is None:
            self._head.append(text)
            return
        room = self._half - self._head_size
        if room > 0:
            self._head.append(text[:room])
            self._head_size += len(self._head[-1])
            text = text[room:]
        if not text:
            return
        self._tail.append(text)
        self._tail_size += len(text)
        while self._tail_size - len(self._tail[0]) >= self._half:
            oldest = len(self._tail.popleft())
            self._tail_size -= oldest
            self._dropped += oldest

    def text(self) -> str:
        head, tail = "".join(self._head), "".join(self._tail)
        if not self._dropped:
            return head + tail
        return (
            f"{head}\n[OpenFactory left out {self._dropped} characters here: "
            f"the output is longer than {self._limit}]\n{tail}"
        )


async def _pump_stream(
    stream: asyncio.StreamReader | None,
    sink: Transcript | list[str],
    on_line: Callable[[str], Awaitable[None]] | None,
) -> None:
    """Sink a subprocess stream without a line-length limit.

    Without ``on_line`` nobody needs whole lines, so the output is kept as it
    comes, and nothing is lost when the wait ends in the middle of a line.

    ``StreamReader.readline`` raises once a single line crosses the stream
    limit (64 KiB by default) — and a sandboxed agent emits NDJSON events
    where one line can carry a whole file. Reading fixed chunks and splitting
    on our own buffer keeps arbitrarily long lines flowing; each forwarded
    line keeps its trailing newline in ``sink`` and arrives without it via
    ``on_line``.
    """
    assert stream is not None
    if on_line is None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while chunk := await stream.read(_READ_CHUNK):
            sink.append(decoder.decode(chunk))
        sink.append(decoder.decode(b"", final=True))
        return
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
            await on_line(line.rstrip("\n"))
    if pending:
        line = pending.decode(errors="replace") + "\n"
        sink.append(line)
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


def docker_failed(result: SandboxResult) -> bool:
    """Whether Docker could not start the container, so the command never ran."""
    return result.returncode == 125


@dataclass
class _Container:
    """The keyword options of `DockerSandbox.build_command`."""

    name: str
    role: str = "agent"
    image: str | None = None
    labels: dict[str, str] | None = None
    volumes: list[tuple[str, str]] = ()
    extra_env: dict[str, str] | None = None
    interactive: bool = False


@dataclass
class _Job:
    """The keyword options of `DockerSandbox.run`."""

    run_id: str
    role: str = "agent"
    image: str | None = None
    on_line: Callable[[str], Awaitable[None]] | None = None
    labels: dict[str, str] | None = None
    volumes: list[tuple[str, str]] = ()
    name: str | None = None
    extra_env: dict[str, str] | None = None


async def _remove_container(docker: str, container: str) -> None:
    removal = await asyncio.create_subprocess_exec(
        docker,
        "rm",
        "-f",
        container,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    await asyncio.wait_for(removal.wait(), timeout=30)


class DockerSandbox:
    # Per-role container profiles. The agent sandbox is the tight one: today's
    # hardening, unchanged. The checks (gate) sandbox runs repo toolchains and
    # e2e suites, so `/tmp` allows exec (go test executes the binaries it
    # links into the temp dir; pytest/pnpm do not need it, but compiled test
    # suites do) and resource limits are roomier for Docker-in-docker. It has
    # no home of its own: the gate mounts one that the whole round shares.
    _PROFILES: ClassVar[dict[str, dict[str, str]]] = {
        "agent": {
            "memory": "2g",
            "cpus": "2",
            "pids_limit": "256",
            "tmp": "/tmp:rw,noexec,nosuid,size=256m,mode=1777",
            "home": "/home/agent:rw,noexec,nosuid,size=256m,mode=1777",
        },
        "checks": {
            "memory": "4g",
            "cpus": "2",
            "pids_limit": "512",
            # `exec` must be spelled out: Docker mounts tmpfs noexec by
            # default unless exec is requested explicitly. go test links its
            # test binaries into the temp dir and runs them from there.
            "tmp": "/tmp:rw,exec,nosuid,size=512m,mode=1777",
        },
        # The quality analyzers read the workspace copy and nothing else: they
        # get no network at all.
        "quality": {
            "memory": "4g",
            "cpus": "2",
            "pids_limit": "256",
            # Opengrep is one self-extracting binary: it unpacks itself into a
            # scratch folder and runs from there, so both must allow `exec` and
            # hold the unpacked program. Only the factory's analyzers run here.
            "tmp": "/tmp:rw,exec,nosuid,size=1g,mode=1777",
            "home": "/home/agent:rw,exec,nosuid,size=1g,mode=1777",
        },
    }

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _profile(self, role: str) -> dict:
        try:
            return self._PROFILES[role]
        except KeyError:
            raise SandboxError(f"unknown sandbox role {role!r}") from None

    def _binary(self) -> str:
        docker = shutil.which("docker")
        if docker is None:
            raise SandboxError(
                "docker was not found. OpenFactory needs Docker to run its "
                "sandboxed agents. For local development without Docker, "
                "enable the test factory with OPENFACTORY_TESTING=1."
            )
        return docker

    def build_command(
        self, host_workspace: Path | None, command: list[str], **options
    ) -> list[str]:
        """Assemble a hardened `docker run` invocation.

        Keyword options are `_Container`'s fields. `volumes` are extra
        `(source, container_path[:ro])` mounts such as an account's storage or
        a gate round's home; `labels` mark the container for the startup
        reconciler (`MANAGED_LABEL` is always set); `extra_env` sets plain
        environment variables, never a secret. Without a workspace the
        container gets an empty one. `interactive` attaches the caller's
        terminal, for a login.
        """
        spec = _Container(**options)
        profile = self._profile(spec.role)
        argv = [
            self._binary(),
            "run",
            "--rm",
            "--init",
            *(["--interactive", "--tty"] if spec.interactive else []),
            "--name",
            spec.name,
        ]
        for key, value in {MANAGED_LABEL: "true", **(spec.labels or {})}.items():
            argv.extend(["--label", f"{key}={value}"])
        argv += ["--network", self._network(spec.role)]
        argv += self._filesystem(host_workspace, profile, spec.volumes)
        argv += self._confinement(profile)
        for key, value in (spec.extra_env or {}).items():
            argv.extend(["--env", f"{key}={value}"])
        argv.extend([spec.image or self._default_image(spec.role), *command])
        return argv

    @staticmethod
    def _filesystem(
        host_workspace: Path | None, profile: dict, volumes: list[tuple[str, str]]
    ) -> list[str]:
        """The read-only root, its scratch mounts, and the volumes."""
        argv = [
            "--read-only",
            "--tmpfs",
            profile["tmp"],
            "--tmpfs",
            "/run:rw,noexec,nosuid,size=64m,mode=755",
            *(["--tmpfs", profile["home"]] if "home" in profile else []),
            *(
                ["--volume", f"{host_workspace}:/workspace"]
                if host_workspace
                else ["--tmpfs", "/workspace:rw,noexec,nosuid,size=16m,mode=1777"]
            ),
        ]
        for host_path, target in volumes:
            argv.extend(["--volume", f"{host_path}:{target}"])
        return argv

    def _confinement(self, profile: dict) -> list[str]:
        """The user, privileges, and resource limits of a container."""
        return [
            "--workdir",
            "/workspace",
            "--user",
            f"{self.settings.sandbox_uid}:{self.settings.sandbox_gid}",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges:true",
            "--ipc",
            "private",
            "--pids-limit",
            profile["pids_limit"],
            "--memory",
            profile["memory"],
            "--memory-swap",
            profile["memory"],
            "--cpus",
            profile["cpus"],
            "--ulimit",
            "nofile=1024:2048",
            "--env",
            "HOME=/home/agent",
        ]

    def _network(self, role: str) -> str:
        if role == "quality":
            return "none"
        return self.settings.checks_network if role == "checks" else self.settings.agent_network

    def _default_image(self, role: str) -> str:
        images = {"checks": self.settings.checks_image, "quality": self.settings.quality_image}
        return images.get(role, self.settings.agent_image)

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
            await _remove_container(self._binary(), name)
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
        name: str,
        on_line,
        bounds: Bounds,
    ) -> SandboxResult:
        """Start one sandbox container and stream it to completion."""
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        stdout, stderr = Transcript(bounds.output), Transcript(bounds.output)

        try:
            await asyncio.wait_for(
                asyncio.gather(
                    _pump_stream(process.stdout, stdout, on_line),
                    _pump_stream(process.stderr, stderr, None),
                    process.wait(),
                ),
                timeout=bounds.seconds,
            )
        except TimeoutError:
            process.kill()
            await process.wait()
            await self._force_remove(name)
            raise SandboxTimeout(
                f"job exceeded the {bounds.seconds}s sandbox timeout", stdout.text() + stderr.text()
            ) from None
        except asyncio.CancelledError:
            # The caller stopped waiting — a user cancellation or a backend
            # shutdown. No sandbox may outlive the run it belongs to, so stop
            # the container too, then let the cancellation propagate.
            await asyncio.shield(self._terminate(process, name))
            raise

        return SandboxResult(
            returncode=process.returncode or 0,
            stdout=stdout.text(),
            stderr=stderr.text(),
            command=argv,
        )

    def _sandbox_context(self, role: str) -> Path | None:
        """Locate the role's Dockerfile in the checkout the backend runs from.

        Looks at the project directory, its parents, and one level below each
        for the usual `openfactory/docker/<role>` layout.
        """
        subdir = role if role in ("checks", "quality") else "agent"
        override = getattr(self.settings, f"{role}_build_context", None)
        candidates: list[Path] = [override] if override is not None else []
        project = self.settings.project_dir
        for base in (project, *project.parents):
            candidates.extend(
                [base / "docker" / subdir, base / "openfactory" / "docker" / subdir]
            )
        for context in candidates:
            if (context / "Dockerfile").is_file():
                return context
        return None

    async def _rebuild_image(self, role: str) -> None:
        """Rebuild the role's local sandbox image from the checkout.

        `openfactory reset` prunes these images while the backend can remain
        up, so a later run would otherwise fail with Docker trying to pull a
        purely local tag.
        """
        image = self._default_image(role)
        context = self._sandbox_context(role)
        if context is None:
            raise SandboxError(
                f"sandbox image {image} is missing and no Dockerfile was found under "
                f"{self.settings.project_dir}. Run `openfactory up` from the "
                "OpenFactory checkout to rebuild it."
            )
        logger.info("rebuilding sandbox image %s from %s", image, context)
        # Two images hold programs whose sources lie in the checkout. A context
        # that the user configured elsewhere has everything it needs.
        name = {"agent": "agent-tools", "quality": "backend"}.get(role)
        sources = context.parent.parent / "src" / name if name else context
        root = sources if sources.is_dir() else context
        await self.build_image(image, ["-f", str(context / "Dockerfile"), str(root)])

    async def build_image(
        self, image: str, arguments: list[str], *, dockerfile: str | None = None
    ) -> None:
        """Run `docker build`, optionally with a Dockerfile given on stdin."""
        build = await asyncio.create_subprocess_exec(
            self._binary(),
            "build",
            "-t",
            image,
            *arguments,
            stdin=asyncio.subprocess.PIPE if dockerfile else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await build.communicate(dockerfile.encode() if dockerfile else None)
        except asyncio.CancelledError:
            if build.returncode is None:
                build.kill()
                await build.wait()
            raise
        if build.returncode != 0:
            detail = (stderr or stdout).decode(errors="replace").strip()
            raise SandboxError(f"could not build the sandbox image {image}: {detail[-2000:]}")

    async def _docker(self, *arguments: str) -> tuple[int, str]:
        """One short docker command: its exit code and combined output."""
        process = await asyncio.create_subprocess_exec(
            self._binary(),
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await process.communicate()
        return process.returncode or 0, output.decode(errors="replace").strip()

    async def image_id(self, image: str) -> str | None:
        """The identity of a local image, or None when it is not there."""
        code, output = await self._docker("image", "inspect", "--format", "{{.Id}}", image)
        return output if code == 0 else None

    async def checks_image_id(self) -> str:
        """The identity of the checks image, which is restored when it is gone."""
        image = self.settings.checks_image
        found = await self.image_id(image)
        if found is None:
            pulled, _ = await self._docker("pull", image)
            if pulled != 0:
                await self._rebuild_image("checks")
            found = await self.image_id(image)
        if found is None:
            raise SandboxError(f"the checks image {image} is missing")
        return found

    def _derive_prefix(self, name: str, files: Path, run_id: str) -> list[str]:
        """`docker run` for `derive_image`, up to the image."""
        profile = self._profile("checks")
        return [
            self._binary(),
            "run",
            "--init",
            "--name",
            name,
            "--label",
            f"{MANAGED_LABEL}=true",
            "--label",
            f"{RUN_LABEL}={run_id}",
            "--network",
            self.settings.checks_network,
            "--volume",
            f"{self.settings.host_path_for(files)}:/workspace:ro",
            "--user",
            "0:0",
            "--security-opt",
            "no-new-privileges:true",
            "--pids-limit",
            profile["pids_limit"],
            "--memory",
            profile["memory"],
            "--memory-swap",
            profile["memory"],
            "--cpus",
            profile["cpus"],
        ]

    async def derive_image(
        self, image: str, command: list[str], files: Path, *, run_id: str
    ) -> SandboxResult:
        """Run ``command`` as root in the checks image; save the result as ``image``.

        The container has the checks' network and limits, and of the host only
        ``files``, read-only. Nothing is saved when the command fails.
        """
        name = _safe_name(f"openfactory-tools-{run_id}-{uuid.uuid4().hex[:8]}")
        argv = [*self._derive_prefix(name, files, run_id), self.settings.checks_image, *command]
        try:
            bounds = Bounds(self.settings.checks_timeout, CHECK_OUTPUT_LIMIT)
            result = await self._execute(argv, name, None, bounds)
            if docker_failed(result):
                raise SandboxError(result.stderr.strip())
            if result.returncode == 0:
                code, output = await self._docker(
                    "commit", "--change", f"LABEL {RUN_LABEL}=", name, image
                )
                if code != 0:
                    raise SandboxError(f"could not save the image {image}: {output}")
            return result
        finally:
            await asyncio.shield(self._force_remove(name))

    async def keep_newest_images(self, repository: str, count: int) -> None:
        """Remove a repository's older images; one that is in use stays."""
        _, output = await self._docker(
            "image", "ls", repository, "--format", "{{.Repository}}:{{.Tag}}"
        )
        for image in output.splitlines()[count:]:
            await self._docker("image", "rm", image)

    async def run(
        self, workspace: Path | None, command: list[str], **options
    ) -> SandboxResult:
        """Run one command in a sandbox; keyword options are `_Job`'s fields."""
        job = _Job(**options)
        role, image = job.role, job.image
        host_workspace = None
        if workspace is not None:
            if os.geteuid() == 0:
                self._chown_tree(workspace)
            host_workspace = self.settings.host_path_for(workspace)
        # One run now performs several sends and gate rounds; a short unique
        # suffix keeps container names collision-free across them.
        name = job.name or _safe_name(f"openfactory-job-{job.run_id}-{uuid.uuid4().hex[:8]}")
        # The run label is always the true run id, so every container stays
        # attributable to its run for the cancel sweep; caller labels ride along.
        labels = {**(job.labels or {}), RUN_LABEL: job.run_id}
        argv = self.build_command(
            host_workspace,
            command,
            name=name,
            role=role,
            image=image,
            labels=labels,
            volumes=job.volumes,
            extra_env=job.extra_env,
        )
        gate = role in ("checks", "quality")
        timeout = self.settings.checks_timeout if gate else self.settings.agent_timeout
        bounds = Bounds(timeout, CHECK_OUTPUT_LIMIT if role == "checks" else None)

        result = await self._execute(argv, name, job.on_line, bounds)
        ours = image in (None, self._default_image(role))
        if ours and result.returncode == 125 and _image_missing(result.stderr):
            # The image is local-only: Docker's pull error is a symptom, not a
            # real registry problem. Rebuild once from the checkout and retry.
            await self._rebuild_image(role)
            result = await self._execute(argv, name, job.on_line, bounds)
        return result


async def remove_run_containers(settings: Settings, run_id: str) -> int:  # noqa: ARG001 - interface signature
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
            await _remove_container(docker, container_id)
        except (OSError, TimeoutError):
            logger.warning(
                "could not remove the sandbox container %s for run %s",
                container_id,
                run_id,
            )
    if ids:
        logger.warning("removed %d leftover sandbox container(s) for run %s", len(ids), run_id)
    return len(ids)


class DindSidecar:
    """A throwaway privileged `docker:dind` daemon for one gate round.

    E2e checks need Docker inside the gate sandbox. The host's socket is not
    an option — the gate executes repository code (Makefile targets, test
    suites) that the implementing agent wrote, and anything that can reach the
    host daemon is effectively privileged. So each gate round gets its own
    short-lived nested daemon instead:

    - `--privileged` is the price of a nested dockerd; it is contained by the
      sidecar's own namespaces and dies with the round.
    - It carries the run label, so cancellation sweeps and the startup
      reconciler remove strays like any other sandbox container.
    - Its `/var/lib/docker` lives in a per-round host directory, so nothing
      (images, containers, caches) survives the round and no run can poison
      the next one's image cache.
    - TLS is off because the daemon is only reachable on the gate network,
      which no OpenFactory service joins; the gate finds it by container
      name through Docker's embedded DNS.

    Callers own the data directory's lifecycle (it sits beside the round's
    staged workspace copy, so the gate's existing cleanup removes it).
    """

    def __init__(self, settings: Settings, run_id: str, *, data_dir: Path) -> None:
        self.settings = settings
        self.run_id = run_id
        self.data_dir = Path(data_dir)
        self.name = _safe_name(f"openfactory-dind-{run_id}-{uuid.uuid4().hex[:8]}")
        self.docker_host = f"tcp://{self.name}:2375"
        self._started = False

    async def start(self) -> str:
        """Launch the sidecar and wait for its daemon to answer.

        Returns the `DOCKER_HOST` value the gate's check containers use.
        """
        self.data_dir.mkdir(parents=True, exist_ok=True)
        await self._launch(self.settings.host_path_for(self.data_dir))
        self._started = True
        await self._wait_until_ready()
        return self.docker_host

    async def _launch(self, host_data) -> None:
        argv = [
            shutil.which("docker") or "docker",
            "run",
            "-d",
            "--privileged",
            "--name",
            self.name,
            "--label",
            f"{MANAGED_LABEL}=true",
            "--label",
            f"{RUN_LABEL}={self.run_id}",
            "--network",
            self.settings.checks_network,
            # The daemon is only reachable on the gate network; no TLS needed.
            "--env",
            "DOCKER_TLS_CERTDIR=",
            "--volume",
            f"{host_data}:/var/lib/docker",
            self.settings.checks_dind_image,
        ]
        process = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=120)
        if process.returncode != 0:
            detail = (stderr or stdout).decode(errors="replace").strip()
            if "not found" in detail and "network" in detail:
                # Compose never creates the gate network (no service joins
                # it by design); `openfactory up` owns its lifecycle.
                detail += " — run `openfactory up` to create it"
            raise SandboxError(f"could not start the docker-in-docker sidecar: {detail[-500:]}")

    async def _wait_until_ready(self) -> None:
        # dockerd needs a moment to come up; poll it through the sidecar's
        # own CLI (`docker exec` runs inside its namespaces, against its own
        # socket) until `docker info` answers.
        deadline = asyncio.get_event_loop().time() + 60
        while asyncio.get_event_loop().time() < deadline:
            probe = await asyncio.create_subprocess_exec(
                shutil.which("docker") or "docker",
                "exec",
                self.name,
                "docker",
                "info",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            if await probe.wait() == 0:
                return
            await asyncio.sleep(0.5)
        await self.stop()
        raise SandboxError("the docker-in-docker sidecar did not become ready within 60s")

    async def stop(self) -> None:
        """Force-remove the sidecar. Best effort; never raises."""
        if not self._started:
            return
        try:
            await _remove_container(shutil.which("docker") or "docker", self.name)
        except (OSError, TimeoutError):
            logger.warning("could not remove the dind sidecar %s", self.name)
        else:
            self._started = False
