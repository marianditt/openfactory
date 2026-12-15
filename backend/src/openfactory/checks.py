"""The static checks gate.

The gate runs named shell commands in a short-lived container (the same
hardened sandbox image, workspace mounted, no model access) before the graph
commits and before it pushes:

- `precommit` checks run after every coding round — lint, format, typecheck.
  Failures go back into the persistent agent session as a report to fix.
- `prepush` checks run once before the push/PR — heavyweight suites that
  should not slow every fix round.

Checks come from three places, merged by name (first match wins):

1. `OPENFACTORY_STATIC_CHECK_COMMAND` — the simple single-command input.
2. `checks:` in the manifest / `OPENFACTORY_CHECKS` — named entries with a
   stage, for multi-language repos.
3. Auto-discovery from the target repository (opt in with
   `OPENFACTORY_CHECKS_AUTO=1`): ruff, make targets, npm scripts, pytest.

The gate container joins the sandbox network (which may allow egress), and an
optional per-repository setup command can install dependencies before checks.
Setup runs once in its own gate container before the checks; installed files
persist in the mounted workspace, so check containers see them. Its output is
kept separate (and trimmed) so setup noise does not bury check diagnostics.
The sandbox image still provides the base toolchain (`uv`, `pnpm`, `ruff`, `pytest`).
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .config import Settings
from .models import CheckSpec
from .sandbox import DockerSandbox, SandboxError

PRECOMMIT = "precommit"
PREPUSH = "prepush"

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

        `setup_command` (when set) is executed in the same gate container as
        each check, before that check's command.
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
    workspace: Path,
    stage: str,
    repo_checks: list[CheckSpec] | None = None,
) -> list[CheckSpec]:
    """The effective checks for one gate stage.

    Per-repository checks (configured in the cockpit, stored in DB) take
    precedence. If none are configured for the repo, fall back to the legacy
    global settings/auto-discovery behavior.
    """
    if repo_checks is not None:
        return [spec for spec in repo_checks if spec.stage == stage]

    manual = [spec for spec in settings.checks if spec.stage == stage]
    if stage == PRECOMMIT and settings.static_check_command:
        if not any(spec.name == "static" for spec in manual):
            manual.insert(
                0, CheckSpec(name="static", command=settings.static_check_command)
            )
    if not settings.checks_auto:
        return manual

    manual_names = {spec.name for spec in manual}
    discovered = [
        spec for spec in discover_checks(workspace) if spec.stage == stage
    ]
    return manual + [spec for spec in discovered if spec.name not in manual_names]


# ── gate runners ─────────────────────────────────────────────────────────────


class DockerGate:
    """Runs checks in the sandbox image: workspace mounted, no model key."""

    def __init__(self, settings: Settings, *, sandbox: DockerSandbox | None = None) -> None:
        self.settings = settings
        self.sandbox = sandbox or DockerSandbox(settings)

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
        if setup_command:
            await emit(
                "log",
                "Running checks setup",
                {"stream": "checks", "command": setup_command},
            )
            # Run setup once in its own container. Workspace files (.venv,
            # node_modules) persist across gate containers, so checks see the
            # installed dependencies without mixing setup noise into check
            # output (which would bury the actual failure diagnostics).
            setup_result = await self._run_one(
                workspace,
                CheckSpec(name="setup", command=setup_command),
                run_id,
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
                return GateOutcome(results=[setup_result])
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
            result = await self._run_one(workspace, check, run_id)
            if result.output:
                for line in result.output.splitlines()[-40:]:
                    await emit(
                        "log", line, {"stream": "checks", "check": check.name}
                    )
            results.append(result)
        return GateOutcome(results=results)

    async def _run_one(
        self, workspace: Path, check: CheckSpec, run_id: str
    ) -> CheckResult:
        # `bash -lc` gives repo commands a normal PATH; the image ships bash.
        command = ["bash", "-lc", check.command]
        name = re.sub(r"[^a-zA-Z0-9_.-]", "-", f"openfactory-gate-{run_id}-{check.name}")
        name = f"{name[:52]}-{uuid.uuid4().hex[:8]}"
        try:
            outcome = await self.sandbox.run(
                workspace,
                command,
                run_id=run_id,
                labels={"openfactory.role": "gate"},
                name=name,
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
