"""The static checks gate.

The gate runs shell commands in a short-lived container (the checks image, no
model access). `openfactory.languages` builds them from the project's own files:

- `setup` commands install the project's dependencies, before either gate.
- `precommit` checks run after every coding round — lint, compile, typecheck.
  Failures go back into the persistent agent session as a report to fix.
- `prepush` checks run once before the push/PR — the test suites, which
  should not slow every fix round.

Checks never touch the run's real workspace: every gate round copies the
workspace to a throwaway directory and mounts the copy, so installers,
caches, build outputs, and anything else a check writes dies with the copy.
A check's only contract is its exit code and output — thumbs up or down,
plus a reason for down. The output is kept whole, in the order it was written
(see `openfactory.factory_results`). The original stays exactly what the implementing
agent made, so the commit guard (see `connectors/repos.py`) faces only the
agent's own edits.

The project's tools come first: what `mise.toml` and `mise.test.toml` declare
is installed once into an image (see `openfactory.toolchain`), and everything
else runs in it. Setup and each check run in separate containers, but one
round's containers share the staged copy and a home directory, so whatever
setup downloads is visible to the round's checks, and only to them. Tools that
cannot be installed and a setup that fails are failed checks: the agents own
the files behind both. With Docker-in-docker enabled, every gate round
also gets a throwaway privileged `docker:dind` sidecar, so e2e suites can
run containers without the gate ever reaching the host daemon.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .config import Settings
from .models import CheckSpec, TestCounts
from .sandbox import DindSidecar, DockerSandbox, SandboxError, SandboxTimeout
from .sandbox.docker import docker_failed
from .test_results import read_results
from .toolchain import ToolsError, tools_image

logger = logging.getLogger(__name__)

SETUP = "setup"
PRECOMMIT = "precommit"
PREPUSH = "prepush"

# Gate copies live here, under the workspaces tree: same filesystem as the
# workspaces (so `cp --reflink=auto` is near-free where the filesystem
# supports it) and covered by the existing host-path mapping for sandbox
# bind mounts.
GATE_STAGE_DIR = ".gate"


@dataclass
class CheckResult:
    name: str
    command: str
    output: str
    # Neither is known for a step that never came to run. One that was stopped
    # has no exit code.
    exit_code: int | None = None
    seconds: float | None = None
    # What its tests found, and the same as JUnit; None and '' without results.
    tests: TestCounts | None = None
    junit: str = ""

    @property
    def passed(self) -> bool:
        return self.exit_code == 0


@dataclass
class GateOutcome:
    results: list[CheckResult]
    # Docker could not run the checks, so the results say nothing about the
    # project; the last one holds the reason.
    unavailable: bool = False

    @property
    def passed(self) -> bool:
        return all(result.passed for result in self.results)

    @property
    def failures(self) -> list[CheckResult]:
        return [result for result in self.results if not result.passed]


@dataclass
class GateOptions:
    """The keyword options of `GateRunner.run`."""

    run_id: str
    emit: Callable


class GateRunner(Protocol):
    async def run(
        self, workspace: Path, checks: list[CheckSpec], **options
    ) -> GateOutcome:
        """Run every check; collect per-check results without early exit.

        Keyword options: `run_id` and `emit`. The project's tools are
        installed first, then every `setup` command runs. When either fails,
        no check runs.
        """


# ── gate runners ─────────────────────────────────────────────────────────────


# `mise exec` puts the declared tools and their environment in reach. Exit code
# 125 is how Docker says that it could not start a container. A check can end
# with it too, when it uses Docker itself, and must not be mistaken for that.
# Both of a check's streams are one, so that errors stay next to what led to them.
_RUN_CHECK = (
    'cd "$2" && mise exec -- bash -c "$1" 2>&1; code=$?; exit $((code == 125 ? 1 : code))'
)


@dataclass
class _Round(GateOptions):
    """One gate round: its options, and what running it has established."""

    directory: Path = Path()
    image: str = ""
    env: dict[str, str] = field(default_factory=dict)
    # The step whose indicator is still spinning.
    running: str | None = "tools"
    results: list[CheckResult] = field(default_factory=list)


class DockerGate:
    """Runs checks against a throwaway copy of the workspace.

    Every gate round gets its own directory with the copy and an empty home,
    deleted afterwards (including on errors and container timeouts). Setup
    and the checks of one round share both, so whatever setup installs is
    visible to the checks — and to nothing else.

    When Docker-in-docker is enabled (the default), each round also gets a
    throwaway privileged `docker:dind` sidecar on the gate network, and every
    setup/check container receives `DOCKER_HOST` pointing at it — e2e suites
    can build images and run containers without the gate ever touching the
    host's daemon. The sidecar's data lives in the round's directory too.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        sandbox: DockerSandbox | None = None,
        dind_factory=DindSidecar,
    ) -> None:
        self.settings = settings
        self.sandbox = sandbox or DockerSandbox(settings)
        self._dind_factory = dind_factory

    def _stage_root(self, run_id: str) -> Path:
        safe = re.sub(r"[^a-zA-Z0-9_.-]", "-", run_id)[:60]
        return self.settings.workspaces_dir / GATE_STAGE_DIR / safe

    async def _stage_round(self, workspace: Path, run_id: str) -> Path:
        """The directory of one gate round: a workspace copy and a home.

        `cp -a --reflink=auto` preserves permissions and symlinks and costs
        almost nothing on filesystems with reflink support (btrfs, XFS); on
        the rest it degrades to a plain copy. A staging failure is an
        infrastructure problem, not a failed check: it propagates and fails
        the run loudly.
        """
        round_dir = self._stage_root(run_id) / uuid.uuid4().hex[:12]
        copy_dir = round_dir / "workspace"
        copy_dir.mkdir(parents=True)
        home = round_dir / "home"
        home.mkdir()
        # The sandbox user is not the backend's user.
        home.chmod(0o1777)
        process = await asyncio.create_subprocess_exec(
            "cp",
            "-a",
            "--reflink=auto",
            f"{workspace.resolve()}/.",
            str(copy_dir),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode != 0:
            await self._remove_round(round_dir)
            raise SandboxError(
                "could not stage the gate's workspace copy: "
                + stderr.decode(errors="replace").strip()[-500:]
            )
        return round_dir

    @staticmethod
    async def _remove_round(round_dir: Path) -> None:
        """Delete a round's directory; best effort, never raises."""
        shutil.rmtree(round_dir, ignore_errors=True)
        try:
            round_dir.parent.rmdir()
        except OSError:
            # Another round still lives under the run's stage root.
            pass

    async def run(
        self, workspace: Path, checks: list[CheckSpec], **options
    ) -> GateOutcome:
        round_ = _Round(**options)
        round_.directory = await self._stage_round(workspace, round_.run_id)
        dind = None
        try:
            round_.image = await self._install_tools(
                round_.directory, round_.run_id, round_.emit
            )
            round_.running = None
            if self.settings.checks_dind:
                # One nested daemon per round: e2e suites get a real Docker
                # without the gate ever touching the host daemon.
                dind = self._dind_factory(
                    self.settings, round_.run_id, data_dir=round_.directory / "docker"
                )
                round_.env["DOCKER_HOST"] = await dind.start()
            return await self._run_steps(round_, checks)
        except ToolsError as exc:
            failure = CheckResult("tools", "install-tools", output=str(exc))
            await self._emit_failure(round_, failure, "tools")
            return GateOutcome(results=[failure])
        except SandboxError as exc:
            failure = CheckResult("docker", "docker", output=str(exc))
            await self._emit_failure(round_, failure, round_.running or "docker")
            return GateOutcome(results=[*round_.results, failure], unavailable=True)
        finally:
            # Every path — passed, failed, sandbox error, container timeout —
            # ends here; a crashed backend is covered by the boot sweep.
            if dind is not None:
                await dind.stop()
            await self._remove_round(round_.directory)

    async def _run_steps(self, round_: _Round, checks: list[CheckSpec]) -> GateOutcome:
        setup = [check for check in checks if check.stage == SETUP]
        for check in setup:
            round_.results.append(await self._run_step(round_, check, 20))
        if all(result.passed for result in round_.results):
            for check in checks:
                if check.stage != SETUP:
                    round_.results.append(await self._run_step(round_, check, 40))
        return GateOutcome(results=round_.results)

    async def _run_step(self, round_: _Round, check: CheckSpec, lines: int) -> CheckResult:
        round_.running = check.name
        await self._emit_state(round_.emit, check.name, "running", command=check.command)
        result = await self._run_one(round_, check)
        await self._emit_output(round_.emit, result, lines)
        await self._emit_state(round_.emit, check.name, "passed" if result.passed else "failed")
        round_.running = None
        return result

    async def _emit_failure(self, round_: _Round, failure: CheckResult, step: str) -> None:
        await self._emit_output(round_.emit, failure, 40)
        await self._emit_state(round_.emit, step, "failed")

    async def _install_tools(self, round_dir: Path, run_id: str, emit) -> str:
        """The image this round runs in, with the project's tools."""
        await self._emit_state(emit, "tools", "running")
        try:
            image = await tools_image(
                self.sandbox, round_dir / "workspace", round_dir / "tools", run_id
            )
        except SandboxTimeout as exc:
            raise ToolsError(f"{exc.output}\n{exc}".strip()) from exc
        await self._emit_state(emit, "tools", "passed")
        return image

    @staticmethod
    async def _emit_state(emit, check: str, state: str, *, command: str | None = None) -> None:
        """Report that one gate step started or how it ended."""
        if check == "tools":
            subject, verbs = "project tools", ("Preparing", "Prepared", "Failed to prepare")
            message = f"{verbs[('running', 'passed', 'failed').index(state)]} {subject}"
        elif state == "running":
            message = f"Running check: {check}"
        else:
            message = f"Check {state}: {check}"
        data = {"stream": "checks", "kind": "progress", "check": check, "state": state}
        if command is not None:
            data["command"] = command
        await emit("log", message, data)

    @staticmethod
    async def _emit_output(emit, result: CheckResult, lines: int) -> None:
        for line in result.output.splitlines()[-lines:]:
            await emit("log", line, {"stream": "checks", "kind": "output", "check": result.name})

    async def _run_one(self, round_: _Round, check: CheckSpec) -> CheckResult:
        round_dir, run_id = round_.directory, round_.run_id
        command = ["bash", "-c", _RUN_CHECK, "check", check.command, check.directory]
        name = re.sub(r"[^a-zA-Z0-9_.-]", "-", f"openfactory-gate-{run_id}-{check.name}")
        name = f"{name[:52]}-{uuid.uuid4().hex[:8]}"
        started = time.monotonic()
        # The time of a file, because files are dated by a slower clock than `time`.
        marker = round_dir / "started"
        marker.touch()
        since = marker.stat().st_mtime
        try:
            outcome = await self.sandbox.run(
                round_dir / "workspace",
                command,
                run_id=run_id,
                role="checks",
                image=round_.image,
                labels={"openfactory.role": "gate"},
                name=name,
                volumes=[(str(self.settings.host_path_for(round_dir / "home")), "/home/agent")],
                extra_env=round_.env,
            )
        except SandboxTimeout as exc:
            return CheckResult(
                check.name,
                check.command,
                output=f"{exc.output}\n{exc}".strip(),
                seconds=time.monotonic() - started,
            )
        if docker_failed(outcome):
            raise SandboxError(outcome.stderr.strip())
        output = (outcome.stdout + outcome.stderr).strip()
        found = read_results(round_dir / "workspace" / check.directory, check.results, since)
        tests, junit = found or (None, "")
        return CheckResult(
            check.name,
            check.command,
            output=output,
            exit_code=outcome.returncode,
            seconds=time.monotonic() - started,
            tests=tests,
            junit=junit,
        )


def get_gate_runner(settings: Settings) -> GateRunner:
    # The deterministic gate belongs to the test factory; production always
    # runs the containerized gate.
    if settings.testing:
        from .testing import FakeGate

        return FakeGate(settings)

    return DockerGate(settings)


def sweep_gate_copies(settings: Settings) -> int:
    """Remove gate copies left behind by a crash; return the runs affected.

    Copies are deleted by the gate itself on every exit path; this sweep is
    the backstop for the one path that cannot clean up — the backend dying
    mid-round. It runs at startup, before the worker can claim any run, so
    nothing in the stage tree can still be in use.
    """
    root = settings.workspaces_dir / GATE_STAGE_DIR
    if not root.is_dir():
        return 0
    count = sum(1 for entry in root.iterdir() if entry.is_dir())
    shutil.rmtree(root, ignore_errors=True)
    if count:
        logger.warning("removed gate copies of %d run(s) left behind by a crash", count)
    return count
