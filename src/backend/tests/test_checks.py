from pathlib import Path
from typing import ClassVar

from openfactory.checks import (
    PRECOMMIT,
    PREPUSH,
    DockerGate,
    discover_checks,
    resolve_checks,
)
from openfactory.config import Settings
from openfactory.models import CheckSpec
from openfactory.sandbox import SandboxError
from openfactory.sandbox.docker import SandboxResult


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        _env_file=None,
        agents_dir=tmp_path / "agents",
        workspaces_dir=tmp_path / "workspaces",
        # Unit tests exercise the gate's copy/report logic; the dind wiring
        # has its own test with a fake sidecar.
        checks_dind=False,
    )
    values.update(overrides)
    return Settings(**values)


def test_discovers_ruff_make_npm_and_pytest(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.ruff]\nline-length = 100\n", encoding="utf-8"
    )
    (tmp_path / "Makefile").write_text(
        "lint:\n\truff check .\n\ntest:\n\tuv run pytest\n", encoding="utf-8"
    )
    (tmp_path / "package.json").write_text(
        '{"scripts": {"lint": "eslint .", "typecheck": "tsc --noEmit"}}',
        encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()

    specs = discover_checks(tmp_path)

    by_name = {spec.name: spec for spec in specs}
    assert by_name["ruff-lint"].command == "ruff check ."
    assert by_name["ruff-lint"].stage == PRECOMMIT
    assert by_name["ruff-format"].command == "ruff format --check ."
    assert by_name["make-lint"].stage == PRECOMMIT
    assert by_name["make-test"].stage == PREPUSH
    assert by_name["npm-lint"].command == "npm run lint"
    assert by_name["npm-typecheck"].command == "npm run typecheck"
    assert by_name["pytest"].stage == PREPUSH


def test_discovery_stays_quiet_without_markers(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'x'\n", encoding="utf-8")

    assert discover_checks(tmp_path) == []

    # A ruff.toml is enough on its own.
    (tmp_path / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
    specs = discover_checks(tmp_path)
    assert {spec.name for spec in specs} == {"ruff-lint", "ruff-format"}


def test_no_checks_configured_means_no_gate(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert resolve_checks(settings, tmp_path, PRECOMMIT) == []
    assert resolve_checks(settings, tmp_path, PREPUSH) == []


def test_saved_repo_checks_are_the_whole_gate(tmp_path: Path) -> None:
    """A repository's saved checks win over the settings entries entirely."""
    settings = _settings(
        tmp_path,
        checks=[CheckSpec(name="lint", command="ruff check .")],
    )
    repo_checks = [CheckSpec(name="saved", command="make lint")]
    specs = resolve_checks(settings, tmp_path, PRECOMMIT, repo_checks=repo_checks)
    assert [spec.name for spec in specs] == ["saved"]
    # An explicitly empty saved list is an explicit choice: nothing runs.
    assert resolve_checks(settings, tmp_path, PRECOMMIT, repo_checks=[]) == []


def test_manifest_checks_run_without_saved_repo_checks(tmp_path: Path) -> None:
    """With no saved repository config, the manifest entries are the gate."""
    settings = _settings(
        tmp_path,
        checks=[
            CheckSpec(name="lint", command="ruff check ."),
            CheckSpec(name="tests", command="pytest -q", stage=PREPUSH),
        ],
    )
    assert [spec.name for spec in resolve_checks(settings, tmp_path, PRECOMMIT)] == [
        "lint"
    ]
    assert [spec.name for spec in resolve_checks(settings, tmp_path, PREPUSH)] == [
        "tests"
    ]


def test_discovered_repo_checks_merge_behind_saved_ones_by_name(
    tmp_path: Path,
) -> None:
    """Per-repo discovery is what the cockpit saves; the merge is by name."""
    (tmp_path / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
    discovered = [
        spec for spec in discover_checks(tmp_path) if spec.stage == PRECOMMIT
    ]
    saved = [CheckSpec(name="ruff-lint", command="./run-lint.sh")]

    merged = saved + [spec for spec in discovered if spec.name != "ruff-lint"]
    settings = _settings(tmp_path)

    by_name = {spec.name: spec for spec in merged}
    # The human's correction wins over the discovered command…
    assert by_name["ruff-lint"].command == "./run-lint.sh"
    # …while the rest of the discovery is kept.
    assert by_name["ruff-format"].command == "ruff format --check ."
    # And the merged list is exactly what the gate would run once saved.
    assert [
        spec.name for spec in resolve_checks(settings, tmp_path, PRECOMMIT, repo_checks=merged)
    ] == ["ruff-lint", "ruff-format"]


def test_stage_split_keeps_heavy_checks_off_every_round(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        checks=[
            CheckSpec(name="lint", command="ruff check ."),
            CheckSpec(name="tests", command="python3 -m pytest -q", stage=PREPUSH),
        ],
    )
    precommit = resolve_checks(settings, tmp_path, PRECOMMIT)
    prepush = resolve_checks(settings, tmp_path, PREPUSH)
    assert [spec.name for spec in precommit] == ["lint"]
    assert [spec.name for spec in prepush] == ["tests"]


class _RecordingSandbox:
    """Stands in for DockerSandbox; scripts results per invocation."""

    def __init__(self, settings: Settings, results: list[SandboxResult]) -> None:
        self.settings = settings
        self.results = list(results)
        self.calls: list[dict] = []

    async def run(
        self,
        workspace,  # noqa: ARG002
        command,
        *,
        run_id,  # noqa: ARG002
        role="agent",  # noqa: ARG002
        on_line=None,  # noqa: ARG002
        labels=None,
        volumes=(),
        name=None,
        extra_env=None,
    ):
        self.calls.append(
            {
                "command": command,
                "labels": labels,
                "volumes": volumes,
                "name": name,
                "extra_env": extra_env,
            }
        )
        return self.results.pop(0)


class _PollutingSandbox:
    """Stands in for DockerSandbox; writes tool junk into whatever it mounts.

    What a real check does through its installers and build tools — a `.venv`,
    `node_modules`, a big build artifact — recorded per invocation with a
    snapshot of one workspace file, so tests can see what the gate saw.
    """

    def __init__(self, settings: Settings, results: list[SandboxResult]) -> None:
        self.settings = settings
        self.results = list(results)
        self.mounts: list[Path] = []
        self.snapshots: list[str] = []

    async def run(
        self,
        workspace,
        command,  # noqa: ARG002
        *,
        run_id,  # noqa: ARG002
        role="agent",  # noqa: ARG002
        on_line=None,  # noqa: ARG002
        labels=None,  # noqa: ARG002
        volumes=(),  # noqa: ARG002
        name=None,  # noqa: ARG002
        extra_env=None,  # noqa: ARG002
    ):
        mount = Path(workspace)
        self.mounts.append(mount)
        if (mount / "app.py").exists():
            self.snapshots.append((mount / "app.py").read_text(encoding="utf-8"))
        (mount / ".venv").mkdir()
        (mount / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
        (mount / "node_modules").mkdir()
        (mount / "node_modules" / "left-pad.js").write_text(
            "module.exports = () => 1\n", encoding="utf-8"
        )
        (mount / "build-dump.bin").write_bytes(b"\0" * (2 * 1024 * 1024))
        return self.results.pop(0)


class _RaisingSandbox:
    """Stands in for DockerSandbox; records the mount, then fails hard."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.mounts: list[Path] = []

    async def run(self, workspace, *args, **kwargs):  # noqa: ARG002
        self.mounts.append(Path(workspace))
        raise SandboxError("docker was not found")


async def _noop_emit(*args, **kwargs) -> None:  # noqa: ARG001
    return None


async def test_docker_gate_runs_all_checks_and_builds_a_report(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sandbox = _RecordingSandbox(
        settings,
        [
            # `format` passes; `lint` fails with oversized output. Both run:
            # the gate never stops at the first failure.
            SandboxResult(0, "all good\n", "", ["bash", "-lc", "ruff format --check ."]),
            SandboxResult(1, "", "E501 line too long\n" + "x" * 3000, ["bash", "-lc", "ruff check ."]),
        ],
    )
    gate = DockerGate(settings, sandbox=sandbox)
    emitted: list[tuple] = []

    async def emit(*args, **kwargs):
        emitted.append((args, kwargs))

    outcome = await gate.run(
        workspace,
        [
            CheckSpec(name="format", command="ruff format --check ."),
            CheckSpec(name="lint", command="ruff check ."),
        ],
        run_id="run_x",
        emit=emit,
    )

    assert outcome.passed is False
    assert [result.name for result in outcome.results] == ["format", "lint"]
    report = outcome.report
    assert 'Check "format" failed:' not in report
    assert 'Check "lint" failed:' in report
    assert 'Check "lint" failed:\n…' in report  # the long output is tail-trimmed
    # Check output is streamed to the run's event log as well.
    assert any("E501 line too long" in str(item) for item in emitted)

    call = sandbox.calls[0]
    assert call["command"][:3] == ["bash", "-lc", "ruff format --check ."]
    # The gate gets no model key; it is not an agent container.
    assert call["labels"] == {"openfactory.role": "gate"}
    assert call["name"].startswith("openfactory-gate-run_x-format-")


async def test_docker_gate_reports_a_sandbox_error_as_a_failure(tmp_path: Path) -> None:
    from openfactory.sandbox import SandboxError

    settings = _settings(tmp_path)

    class _BrokenSandbox(_RecordingSandbox):
        async def run(self, *args, **kwargs):  # noqa: ARG002
            raise SandboxError("docker was not found")

    gate = DockerGate(settings, sandbox=_BrokenSandbox(settings, []))
    workspace = tmp_path / "ws"
    workspace.mkdir()

    async def emit(*args, **kwargs):  # noqa: ARG001
        return None

    outcome = await gate.run(
        workspace, [CheckSpec(name="lint", command="ruff check .")], run_id="run_x", emit=emit
    )
    assert outcome.passed is False
    assert "docker was not found" in outcome.report


async def test_docker_gate_runs_setup_once_before_checks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    (tmp_path / "ws").mkdir()
    sandbox = _RecordingSandbox(
        settings,
        [
            SandboxResult(0, "+ dep==1.0\n", "", ["bash", "-lc", "make install"]),
            SandboxResult(0, "ok\n", "", ["bash", "-lc", "ruff check ."]),
            SandboxResult(0, "ok\n", "", ["bash", "-lc", "pytest"]),
        ],
    )
    gate = DockerGate(settings, sandbox=sandbox)
    emitted: list[tuple] = []

    async def emit(*args, **kwargs):
        emitted.append((args, kwargs))

    outcome = await gate.run(
        tmp_path / "ws",
        [
            CheckSpec(name="lint", command="ruff check ."),
            CheckSpec(name="test", command="pytest"),
        ],
        run_id="run_x",
        emit=emit,
        setup_command="make install",
    )

    assert outcome.passed is True
    # Setup runs once in its own container, in the same staged copy as the
    # checks: installed files are visible to this round's checks (and are
    # thrown away with the copy afterwards).
    assert [call["command"] for call in sandbox.calls] == [
        ["bash", "-lc", "make install"],
        ["bash", "-lc", "ruff check ."],
        ["bash", "-lc", "pytest"],
    ]
    # They also share one home, where package managers put the runtimes they
    # download, and it is gone after the round.
    ((home, target),) = sandbox.calls[0]["volumes"]
    assert target == "/home/agent"
    assert all(call["volumes"] == [(home, target)] for call in sandbox.calls)
    assert not Path(home).exists()
    assert any("Running checks setup" in str(item) for item in emitted)
    assert any("Setup finished." in str(item) for item in emitted)


async def test_docker_gate_setup_failure_skips_checks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    sandbox = _RecordingSandbox(
        settings,
        [SandboxResult(1, "", "uv: not found\n", ["bash", "-lc", "make install"])],
    )
    gate = DockerGate(settings, sandbox=sandbox)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    async def emit(*args, **kwargs):  # noqa: ARG001
        return None

    outcome = await gate.run(
        workspace,
        [CheckSpec(name="lint", command="ruff check .")],
        run_id="run_x",
        emit=emit,
        setup_command="make install",
    )

    assert outcome.passed is False
    assert outcome.prepared is False
    assert [result.name for result in outcome.results] == ["setup"]
    assert "uv: not found" in outcome.report
    # The check never ran.
    assert [call["command"] for call in sandbox.calls] == [
        ["bash", "-lc", "make install"],
    ]


async def test_gate_pollution_dies_with_the_copy(tmp_path: Path) -> None:
    """Checks write freely — and none of it reaches the run's real workspace.

    A gate that installs a `.venv`, links `node_modules`, and drops a big
    build artifact into its working directory must leave the original
    workspace exactly as the agent made it, and the copy must be gone.
    """
    settings = _settings(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    before = sorted(path.name for path in workspace.iterdir())

    sandbox = _PollutingSandbox(
        settings,
        [SandboxResult(0, "ok\n", "", ["bash", "-lc", "make lint"])],
    )
    gate = DockerGate(settings, sandbox=sandbox)

    outcome = await gate.run(
        workspace,
        [CheckSpec(name="lint", command="make lint")],
        run_id="run_x",
        emit=_noop_emit,
    )

    assert outcome.passed is True
    # The original is untouched: exactly what the agent left.
    assert sorted(path.name for path in workspace.iterdir()) == before
    # The gate worked on a throwaway copy under the stage tree, not the
    # original…
    mount = sandbox.mounts[0]
    assert mount != workspace
    assert mount.is_relative_to(settings.workspaces_dir / ".gate")
    # …and the copy (junk included) is gone afterwards.
    assert not mount.exists()


async def test_gate_removes_the_copy_when_the_sandbox_fails(tmp_path: Path) -> None:
    """A sandbox error mid-gate still cleans the staged copy up."""
    settings = _settings(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    sandbox = _RaisingSandbox(settings)
    gate = DockerGate(settings, sandbox=sandbox)

    outcome = await gate.run(
        workspace,
        [CheckSpec(name="lint", command="make lint")],
        run_id="run_x",
        emit=_noop_emit,
    )

    assert outcome.passed is False
    assert "docker was not found" in outcome.report
    assert not sandbox.mounts[0].exists()
    assert sorted(path.name for path in workspace.iterdir()) == ["app.py"]


async def test_gate_fix_round_runs_on_a_fresh_copy(tmp_path: Path) -> None:
    """A failing round, an agent fix in the original, a passing re-gate.

    The second round must stage a *fresh* copy (carrying the fix, not the
    first round's junk), and every copy must be deleted afterwards.
    """
    settings = _settings(tmp_path)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "app.py").write_text("VALUE = 1\n", encoding="utf-8")

    sandbox = _PollutingSandbox(
        settings,
        [
            SandboxResult(1, "", "E501 line too long\n", ["bash", "-lc", "make lint"]),
            SandboxResult(0, "ok\n", "", ["bash", "-lc", "make lint"]),
        ],
    )
    gate = DockerGate(settings, sandbox=sandbox)

    first = await gate.run(
        workspace,
        [CheckSpec(name="lint", command="make lint")],
        run_id="run_x",
        emit=_noop_emit,
    )
    assert first.passed is False

    # The agent fixes the original workspace; the first round's pollution
    # never happened there.
    assert sorted(path.name for path in workspace.iterdir()) == ["app.py"]
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    second = await gate.run(
        workspace,
        [CheckSpec(name="lint", command="make lint")],
        run_id="run_x",
        emit=_noop_emit,
    )

    assert second.passed is True
    # A fresh copy per round: different directories, the second one carrying
    # the agent's fix.
    assert sandbox.mounts[0] != sandbox.mounts[1]
    assert sandbox.snapshots == ["VALUE = 1\n", "VALUE = 2\n"]
    assert not sandbox.mounts[0].exists()
    assert not sandbox.mounts[1].exists()
    # And the original still carries only the agent's work.
    assert sorted(path.name for path in workspace.iterdir()) == ["app.py"]


def test_sweep_removes_crash_leftover_copies(tmp_path: Path) -> None:
    """The boot backstop clears copies a crashed backend could not."""
    from openfactory.checks import sweep_gate_copies

    settings = _settings(tmp_path)
    leftover = settings.workspaces_dir / ".gate" / "run_dead" / "abc123"
    leftover.mkdir(parents=True)
    (leftover / "junk.bin").write_bytes(b"\0" * 16)

    assert sweep_gate_copies(settings) == 1
    assert not (settings.workspaces_dir / ".gate").exists()
    # A clean tree is a no-op.
    assert sweep_gate_copies(settings) == 0


class _FakeDind:
    """Stands in for DindSidecar; records lifecycle without touching Docker."""

    instances: ClassVar[list["_FakeDind"]] = []

    def __init__(self, settings, run_id, *, data_dir) -> None:  # noqa: ARG002
        self.run_id = run_id
        self.data_dir = Path(data_dir)
        self.stopped = False
        type(self).instances.append(self)

    async def start(self) -> str:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        return f"tcp://dind-{self.run_id}:2375"

    async def stop(self) -> None:
        self.stopped = True


async def test_gate_runs_checks_against_the_dind_sidecar(tmp_path: Path) -> None:
    """A round with dind enabled points every container at the sidecar.

    Setup and each check get `DOCKER_HOST`; the sidecar and its data
    directory are removed with the round, whatever the outcome.
    """
    settings = _settings(tmp_path, checks_dind=True)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sandbox = _RecordingSandbox(
        settings,
        [
            SandboxResult(0, "+ dep\n", "", ["bash", "-lc", "make install"]),
            SandboxResult(0, "ok\n", "", ["bash", "-lc", "docker version"]),
        ],
    )
    gate = DockerGate(settings, sandbox=sandbox, dind_factory=_FakeDind)

    outcome = await gate.run(
        workspace,
        [CheckSpec(name="e2e", command="docker version")],
        run_id="run_dind",
        emit=_noop_emit,
        setup_command="make install",
    )

    assert outcome.passed is True
    dind = _FakeDind.instances[-1]
    assert dind.stopped, "the sidecar must be stopped with the round"
    assert not dind.data_dir.exists(), "the sidecar's data dir must be cleaned"
    for call in sandbox.calls:
        assert call["extra_env"] == {"DOCKER_HOST": f"tcp://dind-{dind.run_id}:2375"}


async def test_gate_reports_a_dind_startup_failure(tmp_path: Path) -> None:
    """A sidecar that never comes up fails the round loudly as one result."""

    class _BrokenDind(_FakeDind):
        async def start(self) -> str:
            raise SandboxError("the docker-in-docker sidecar did not become ready")

    settings = _settings(tmp_path, checks_dind=True)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    sandbox = _RecordingSandbox(settings, [])
    gate = DockerGate(settings, sandbox=sandbox, dind_factory=_BrokenDind)

    outcome = await gate.run(
        workspace,
        [CheckSpec(name="e2e", command="docker version")],
        run_id="run_dead",
        emit=_noop_emit,
    )

    assert outcome.passed is False
    assert outcome.prepared is False
    assert outcome.results[0].name == "docker"
    assert "sidecar" in outcome.results[0].output
    assert sandbox.calls == [], "no check container may run without the daemon"
    dind = _BrokenDind.instances[-1]
    assert dind.stopped
