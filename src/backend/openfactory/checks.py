"""The static checks gate.

The gate runs named shell commands in a short-lived container (the toolchain
checks image, no model access) before the graph commits and before
it pushes:

- `precommit` checks run after every coding round — lint, format, typecheck.
  Failures go back into the persistent agent session as a report to fix.
- `prepush` checks run once before the push/PR — heavyweight suites that
  should not slow every fix round.

Checks never touch the run's real workspace: every gate round copies the
workspace to a throwaway directory and mounts the copy, so installers,
caches, build outputs, and anything else a check writes dies with the copy.
A check's only contract is its exit code and output — thumbs up or down,
plus a reason for down. The original stays exactly what the implementing
agent made, so the commit guard (see `connectors/repos.py`) faces only the
agent's own edits.

Checks come from two places:

1. The repository's saved configuration (edited or discovered in the
   cockpit, stored per repo) — an explicit, possibly empty list always
   wins.
2. `checks:` in the manifest / `OPENFACTORY_CHECKS` — named entries with
   a stage, for multi-language repos. With no saved repository config,
   these are the whole gate.

An optional per-repository setup command can install dependencies before
checks. Setup and each check run in separate containers, but one round's
containers share the staged copy and a home directory. Dependencies, and the
tools and runtimes that package managers download into the home (uv's Python
versions, Go toolchains), are therefore visible to the round's checks, and
only to them. The image ships the package managers and build tools: its root
filesystem is read-only. With Docker-in-docker enabled, every gate round
also gets a throwaway privileged `docker:dind` sidecar, so e2e suites can
run containers without the gate ever reaching the host daemon.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .config import Settings
from .models import CheckSpec
from .sandbox import DindSidecar, DockerSandbox, SandboxError

logger = logging.getLogger(__name__)

PRECOMMIT = "precommit"
PREPUSH = "prepush"

# Gate copies live here, under the workspaces tree: same filesystem as the
# workspaces (so `cp --reflink=auto` is near-free where the filesystem
# supports it) and covered by the existing host-path mapping for sandbox
# bind mounts.
GATE_STAGE_DIR = ".gate"

# Keep reports small enough for events, interrupts, and fix prompts.
_CHECK_OUTPUT_LIMIT = 2000
_REPORT_LIMIT = 6000


@dataclass
class CheckResult:
    name: str
    command: str
    passed: bool
    output: str


@dataclass
class GateOutcome:
    results: list[CheckResult]
    # False when no check could start: the setup command or the round's
    # Docker daemon failed, and `results` holds that one failure.
    prepared: bool = True

    @property
    def passed(self) -> bool:
        return all(result.passed for result in self.results)

    @property
    def failures(self) -> list[CheckResult]:
        return [result for result in self.results if not result.passed]

    @property
    def report(self) -> str:
        """A short human-readable failure report ('' when everything passed)."""
        if self.passed:
            return ""
        parts = []
        for result in self.failures:
            output = result.output.strip()
            if len(output) > _CHECK_OUTPUT_LIMIT:
                output = "…" + output[-_CHECK_OUTPUT_LIMIT:]
            parts.append(f'Check "{result.name}" failed:\n{output or "(no output)"}')
        report = "\n\n".join(parts)
        if len(report) > _REPORT_LIMIT:
            report = "…" + report[-_REPORT_LIMIT:]
        return report


class GateRunner(Protocol):
    async def run(
        self,
        workspace: Path,
        checks: list[CheckSpec],
        *,
        run_id: str,
        emit,
        setup_command: str = "",
    ) -> GateOutcome:
        """Run every check; collect per-check results without early exit.

        `setup_command` (when set) runs once, before the checks. When it
        fails, no check runs and the outcome is not `prepared`.
        """


# ── discovery ────────────────────────────────────────────────────────────────


def _has_ruff_config(workspace: Path) -> bool:
    if any((workspace / name).is_file() for name in ("ruff.toml", ".ruff.toml")):
        return True
    pyproject = workspace / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        text = pyproject.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return re.search(r"^\[tool\.ruff", text, re.MULTILINE) is not None


def _makefile_targets(workspace: Path) -> set[str]:
    makefile = workspace / "Makefile"
    if not makefile.is_file():
        return set()
    try:
        text = makefile.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return set()
    return set(re.findall(r"^([a-zA-Z0-9_.-]+):", text, re.MULTILINE))


def _npm_scripts(workspace: Path) -> dict[str, str]:
    package_json = workspace / "package.json"
    if not package_json.is_file():
        return {}
    try:
        payload = json.loads(package_json.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    scripts = payload.get("scripts")
    return scripts if isinstance(scripts, dict) else {}


def discover_checks(workspace: Path) -> list[CheckSpec]:
    """Best-effort checks derived from the repository itself.

    Only conventions whose tooling ships in the sandbox image are proposed.
    Explicitly configured checks override any of these by name.
    """
    specs: list[CheckSpec] = []

    if _has_ruff_config(workspace):
        specs.append(CheckSpec(name="ruff-lint", command="ruff check ."))
        specs.append(
            CheckSpec(name="ruff-format", command="ruff format --check .")
        )

    targets = _makefile_targets(workspace)
    if "lint" in targets:
        specs.append(CheckSpec(name="make-lint", command="make lint"))
    if "test" in targets:
        specs.append(CheckSpec(name="make-test", command="make test", stage=PREPUSH))

    scripts = _npm_scripts(workspace)
    if "lint" in scripts:
        specs.append(CheckSpec(name="npm-lint", command="npm run lint"))
    if "typecheck" in scripts:
        specs.append(CheckSpec(name="npm-typecheck", command="npm run typecheck"))

    has_tests = (workspace / "tests").is_dir() or bool(
        list(workspace.glob("test_*.py"))
    )
    if has_tests:
        specs.append(
            CheckSpec(name="pytest", command="python3 -m pytest -q", stage=PREPUSH)
        )

    return specs


def resolve_checks(
    settings: Settings,
    workspace: Path,  # noqa: ARG001 - interface signature
    stage: str,
    repo_checks: list[CheckSpec] | None = None,
) -> list[CheckSpec]:
    """The effective checks for one gate stage.

    Per-repository checks (configured or discovered in the cockpit, stored
    in DB) take precedence. With no saved repository config, the manifest's
    `checks:` entries are the whole gate.
    """
    if repo_checks is not None:
        return [spec for spec in repo_checks if spec.stage == stage]
    return [spec for spec in settings.checks if spec.stage == stage]


# ── gate runners ─────────────────────────────────────────────────────────────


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
        self,
        workspace: Path,
        checks: list[CheckSpec],
        *,
        run_id: str,
        emit,
        setup_command: str = "",
    ) -> GateOutcome:
        results: list[CheckResult] = []
        round_dir = await self._stage_round(workspace, run_id)
        dind = None
        docker_env: dict[str, str] = {}
        try:
            if self.settings.checks_dind:
                # One nested daemon per round: e2e suites get a real Docker
                # without the gate ever touching the host daemon.
                dind = self._dind_factory(self.settings, run_id, data_dir=round_dir / "docker")
                try:
                    docker_env["DOCKER_HOST"] = await dind.start()
                except SandboxError as exc:
                    await emit("log", str(exc), {"stream": "checks", "check": "docker"})
                    return GateOutcome(
                        results=[
                            CheckResult(
                                "docker", "docker-in-docker sidecar", passed=False, output=str(exc)
                            )
                        ],
                        prepared=False,
                    )
            if setup_command:
                await emit(
                    "log",
                    "Running checks setup",
                    {"stream": "checks", "command": setup_command},
                )
                # Once per round, apart from the checks, so that setup noise
                # never mixes into their output.
                setup_result = await self._run_one(
                    round_dir,
                    CheckSpec(name="setup", command=setup_command),
                    run_id,
                    extra_env=docker_env,
                )
                if setup_result.output:
                    for line in setup_result.output.splitlines()[-20:]:
                        await emit("log", line, {"stream": "checks", "check": "setup"})
                if not setup_result.passed:
                    await emit(
                        "log",
                        "Setup failed; checks were not run.",
                        {"stream": "checks", "check": "setup"},
                    )
                    return GateOutcome(results=[setup_result], prepared=False)
                await emit(
                    "log",
                    "Setup finished.",
                    {"stream": "checks", "check": "setup"},
                )

            for check in checks:
                await emit(
                    "log",
                    f"Running check: {check.name}",
                    {"stream": "checks", "check": check.name, "command": check.command},
                )
                result = await self._run_one(round_dir, check, run_id, extra_env=docker_env)
                if result.output:
                    for line in result.output.splitlines()[-40:]:
                        await emit(
                            "log", line, {"stream": "checks", "check": check.name}
                        )
                results.append(result)
            return GateOutcome(results=results)
        finally:
            # Every path — passed, failed, sandbox error, container timeout —
            # ends here; a crashed backend is covered by the boot sweep.
            if dind is not None:
                await dind.stop()
            await self._remove_round(round_dir)

    async def _run_one(
        self,
        round_dir: Path,
        check: CheckSpec,
        run_id: str,
        *,
        extra_env: dict[str, str] | None = None,
    ) -> CheckResult:
        # `bash -lc` gives repo commands a normal PATH; the image ships bash.
        command = ["bash", "-lc", check.command]
        name = re.sub(r"[^a-zA-Z0-9_.-]", "-", f"openfactory-gate-{run_id}-{check.name}")
        name = f"{name[:52]}-{uuid.uuid4().hex[:8]}"
        try:
            outcome = await self.sandbox.run(
                round_dir / "workspace",
                command,
                run_id=run_id,
                role="checks",
                labels={"openfactory.role": "gate"},
                name=name,
                volumes=[(str(self.settings.host_path_for(round_dir / "home")), "/home/agent")],
                extra_env=extra_env,
            )
        except SandboxError as exc:
            return CheckResult(check.name, check.command, passed=False, output=str(exc))
        output = (outcome.stdout + outcome.stderr).strip()
        return CheckResult(
            check.name, check.command, passed=outcome.returncode == 0, output=output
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
