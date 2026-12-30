import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import pytest

from openfactory.checks import (
    _RUN_CHECK,
    PRECOMMIT,
    PREPUSH,
    DockerGate,
    discover_checks,
    resolve_checks,
)
from openfactory.config import Settings
from openfactory.models import CheckSpec
from openfactory.sandbox import SandboxError, SandboxTimeout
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


def test_discovery_proposes_the_commands_a_project_names_itself() -> None:
    specs = discover_checks(
        {
            "Makefile": "lint:\n\ttrue\n\ntest: lint\n\ttrue\n\ndeploy:\n\ttrue\n",
            "package.json": '{"scripts": {"lint": "x", "typecheck": "y", "start": "z"}}',
            "mise.toml": '[tasks.test]\nrun = "x"\n',
        }
    )

    assert [(spec.command, spec.stage) for spec in specs] == [
        ("make lint", PRECOMMIT),
        ("make test", PREPUSH),
        ("npm run lint", PRECOMMIT),
        ("npm run typecheck", PRECOMMIT),
        ("mise run test", PREPUSH),
    ]


def test_discovery_guesses_no_tool_and_survives_broken_files() -> None:
    assert discover_checks({}) == []
    assert discover_checks({"package.json": "[1]", "mise.toml": "x = [", "Makefile": ""}) == []


def test_no_checks_configured_means_no_gate(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert resolve_checks(settings, PRECOMMIT) == []
    assert resolve_checks(settings, PREPUSH) == []


def test_saved_repo_checks_are_the_whole_gate(tmp_path: Path) -> None:
    """A repository's saved checks win over the settings entries entirely."""
    settings = _settings(
        tmp_path,
        checks=[CheckSpec(name="lint", command="ruff check .")],
    )
    repo_checks = [CheckSpec(name="saved", command="make lint")]
    specs = resolve_checks(settings, PRECOMMIT, repo_checks=repo_checks)
    assert [spec.name for spec in specs] == ["saved"]
    # An explicitly empty saved list is an explicit choice: nothing runs.
    assert resolve_checks(settings, PRECOMMIT, repo_checks=[]) == []


def test_manifest_checks_run_without_saved_repo_checks(tmp_path: Path) -> None:
    """With no saved repository config, the manifest entries are the gate."""
    settings = _settings(
        tmp_path,
        checks=[
            CheckSpec(name="lint", command="ruff check ."),
            CheckSpec(name="tests", command="pytest -q", stage=PREPUSH),
        ],
    )
    assert [spec.name for spec in resolve_checks(settings, PRECOMMIT)] == [
        "lint"
    ]
    assert [spec.name for spec in resolve_checks(settings, PREPUSH)] == [
        "tests"
    ]


def test_stage_split_keeps_heavy_checks_off_every_round(tmp_path: Path) -> None:
    settings = _settings(
        tmp_path,
        checks=[
            CheckSpec(name="lint", command="ruff check ."),
            CheckSpec(name="tests", command="python3 -m pytest -q", stage=PREPUSH),
        ],
    )
    precommit = resolve_checks(settings, PRECOMMIT)
    prepush = resolve_checks(settings, PREPUSH)
    assert [spec.name for spec in precommit] == ["lint"]
    assert [spec.name for spec in prepush] == ["tests"]


@dataclass
class _RunOptions:
    """The keyword arguments of `DockerSandbox.run`; unknown ones are refused."""

    run_id: str
    role: str = "agent"
    image: str | None = None
    on_line: Callable | None = None
    labels: dict | None = None
    volumes: tuple = ()
    name: str | None = None
    extra_env: dict | None = None


class _RecordingSandbox:
    """Stands in for DockerSandbox; scripts results per invocation."""

    def __init__(self, settings: Settings, results: list[SandboxResult]) -> None:
        self.settings = settings
        self.results = list(results)
        self.calls: list[dict] = []
        self.images = {settings.checks_image: "sha256:base"}
        self.installs: list[tuple[str, list[str]]] = []
        self.install_result = SandboxResult(0, "", "", [])

    async def checks_image_id(self) -> str:
        return self.images[self.settings.checks_image]

    async def image_id(self, image: str) -> str | None:
        return self.images.get(image)

    async def derive_image(self, image, command, files, *, run_id) -> SandboxResult:  # noqa: ARG002
        assert command == ["install-tools"]
        self.installs.append((image, sorted(path.name for path in files.iterdir())))
        if self.install_result.returncode == 0:
            self.images[image] = "sha256:derived"
        return self.install_result

    async def keep_newest_images(self, repository: str, count: int) -> None:
        pass

    async def run(self, workspace, command, **kwargs):  # noqa: ARG002
        options = _RunOptions(**kwargs)
        self.calls.append(
            {
                "command": command,
                "image": options.image,
                "labels": options.labels,
                "volumes": options.volumes,
                "name": options.name,
                "extra_env": options.extra_env,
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

    async def run(self, workspace, command, **kwargs):  # noqa: ARG002
        _RunOptions(**kwargs)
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

    def __init__(self, settings: Settings, error: SandboxError) -> None:
        self.settings = settings
        self.error = error
        self.mounts: list[Path] = []

    async def run(self, workspace, *args, **kwargs):  # noqa: ARG002
        self.mounts.append(Path(workspace))
        raise self.error


async def _noop_emit(*args, **kwargs) -> None:  # noqa: ARG001
    return None


class _Emitted(list):
    """Every emitted event as `(args, kwargs)`."""

    async def emit(self, *args, **kwargs) -> None:
        self.append((args, kwargs))


def _workspace(tmp_path: Path) -> Path:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    return workspace


async def _run_gate(gate, workspace: Path, emit=_noop_emit, command: str = "x", **options):
    """One gate round with a single `lint` check."""
    checks = [CheckSpec(name="lint", command=command)]
    return await gate.run(workspace, checks, run_id="run_x", emit=emit, **options)


async def test_docker_gate_runs_all_checks_and_keeps_their_output(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    workspace = _workspace(tmp_path)
    sandbox = _RecordingSandbox(
        settings,
        [
            # `format` passes; `lint` fails with oversized output. Both run:
            # the gate never stops at the first failure.
            SandboxResult(0, "all good\n", "", []),
            SandboxResult(1, "", "E501 line too long\n" + "x" * 3000, []),
        ],
    )
    gate = DockerGate(settings, sandbox=sandbox)
    emitted = _Emitted()

    outcome = await gate.run(
        workspace,
        [
            CheckSpec(name="format", command="ruff format --check ."),
            CheckSpec(name="lint", command="ruff check ."),
        ],
        run_id="run_x",
        emit=emitted.emit,
    )

    assert outcome.passed is False
    assert [result.name for result in outcome.results] == ["format", "lint"]
    (failure,) = outcome.failures
    assert (failure.name, failure.exit_code) == ("lint", 1)
    assert failure.output == "E501 line too long\n" + "x" * 3000  # nothing is cut
    # Check output is streamed to the run's event log as well.
    assert any("E501 line too long" in str(item) for item in emitted)

    call = sandbox.calls[0]
    assert call["command"] == ["bash", "-c", _RUN_CHECK, "check", "ruff format --check ."]
    # The gate gets no model key; it is not an agent container.
    assert call["labels"] == {"openfactory.role": "gate"}
    assert call["name"].startswith("openfactory-gate-run_x-format-")


async def test_a_docker_failure_is_never_the_projects(tmp_path: Path) -> None:
    """Docker missing, or refusing to start the container: no check failed."""
    settings = _settings(tmp_path)
    workspace = _workspace(tmp_path)
    refused = SandboxResult(125, "", "docker: network openfactory-gate not found.\n", [])

    for sandbox, reason in (
        (_RaisingSandbox(settings, SandboxError("docker was not found")), "was not found"),
        (_RecordingSandbox(settings, [refused]), "network openfactory-gate"),
    ):
        outcome = await _run_gate(DockerGate(settings, sandbox=sandbox), workspace)
        assert outcome.unavailable is True
        assert outcome.passed is False
        assert reason in outcome.failures[-1].output


async def test_a_check_that_runs_too_long_is_a_failed_check(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    workspace = _workspace(tmp_path)
    timeout = SandboxTimeout("job exceeded the 5s sandbox timeout", "test_a passed\ntest_b ")
    sandbox = _RaisingSandbox(settings, timeout)

    outcome = await _run_gate(DockerGate(settings, sandbox=sandbox), workspace)

    assert outcome.unavailable is False
    (failure,) = outcome.failures
    assert (failure.name, failure.exit_code) == ("lint", None)
    # What it wrote until then shows where it hung.
    assert failure.output == "test_a passed\ntest_b \njob exceeded the 5s sandbox timeout"


async def test_checks_run_in_the_image_with_the_projects_tools(tmp_path: Path) -> None:
    """Installed once per list; a changed list never touches another's image."""
    settings = _settings(tmp_path)
    workspace = _workspace(tmp_path)
    ok = SandboxResult(0, "", "", [])
    sandbox = _RecordingSandbox(settings, [ok] * 5)
    gate = DockerGate(settings, sandbox=sandbox)

    async def image_of_a_round() -> str:
        outcome = await _run_gate(gate, workspace)
        assert outcome.passed is True
        return sandbox.calls[-1]["image"]

    assert await image_of_a_round() == settings.checks_image
    (workspace / "mise.toml").write_text('[tools]\nnode = "24"\n', encoding="utf-8")
    (workspace / "secret.txt").write_text("not for the installer", encoding="utf-8")
    source_only = await image_of_a_round()
    assert await image_of_a_round() == source_only
    (workspace / "mise.test.toml").write_text('[tools]\nninja = "1"\n', encoding="utf-8")
    with_tests = await image_of_a_round()
    assert with_tests != source_only
    # The base image counts too: a new release starts from its own.
    sandbox.images[settings.checks_image] = "sha256:other"
    assert await image_of_a_round() != with_tests

    assert [files for _, files in sandbox.installs] == [
        ["mise.toml"],
        ["mise.test.toml", "mise.toml"],
        ["mise.test.toml", "mise.toml"],
    ]


async def test_tools_that_cannot_be_installed_are_a_failed_check(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    workspace = _workspace(tmp_path)
    (workspace / "mise.toml").write_text("[tools]\nnope = '1'\n", encoding="utf-8")
    sandbox = _RecordingSandbox(settings, [])
    sandbox.install_result = SandboxResult(1, "", "nope not found in registry\n", [])

    outcome = await _run_gate(DockerGate(settings, sandbox=sandbox), workspace)

    assert outcome.unavailable is False
    assert [result.name for result in outcome.results] == ["tools"]
    assert "nope not found" in outcome.results[0].output
    assert sandbox.calls == []


async def test_docker_gate_runs_setup_once_before_checks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    (tmp_path / "ws").mkdir()
    sandbox = _RecordingSandbox(
        settings,
        [
            SandboxResult(0, "+ dep==1.0\n", "", []),
            SandboxResult(0, "ok\n", "", []),
            SandboxResult(0, "ok\n", "", []),
        ],
    )
    gate = DockerGate(settings, sandbox=sandbox)
    emitted = _Emitted()

    outcome = await gate.run(
        tmp_path / "ws",
        [
            CheckSpec(name="lint", command="ruff check ."),
            CheckSpec(name="test", command="pytest"),
        ],
        run_id="run_x",
        emit=emitted.emit,
        setup_command="make install",
    )

    assert outcome.passed is True
    assert [result.name for result in outcome.results] == ["setup", "lint", "test"]
    # Setup runs once in its own container, in the same staged copy as the
    # checks: installed files are visible to this round's checks (and are
    # thrown away with the copy afterwards).
    assert [call["command"] for call in sandbox.calls] == [
        ["bash", "-c", _RUN_CHECK, "check", "make install"],
        ["bash", "-c", _RUN_CHECK, "check", "ruff check ."],
        ["bash", "-c", _RUN_CHECK, "check", "pytest"],
    ]
    # They also share one home, where package managers put the runtimes they
    # download, and it is gone after the round.
    ((home, target),) = sandbox.calls[0]["volumes"]
    assert target == "/home/agent"
    assert all(call["volumes"] == [(home, target)] for call in sandbox.calls)
    assert not Path(home).exists()
    messages = [_message(item) for item in emitted]
    assert messages.index("Running check: setup") < messages.index("Check passed: setup")
    assert "Running checks setup" not in messages
    assert "Setup finished." not in messages


async def test_docker_gate_setup_failure_skips_checks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    sandbox = _RecordingSandbox(
        settings,
        [SandboxResult(1, "", "uv: not found\n", [])],
    )
    gate = DockerGate(settings, sandbox=sandbox)
    workspace = _workspace(tmp_path)
    emitted = _Emitted()

    outcome = await _run_gate(
        gate, workspace, emitted.emit, "ruff check .", setup_command="make install"
    )

    assert outcome.passed is False
    assert outcome.unavailable is False
    assert [result.name for result in outcome.results] == ["setup"]
    assert "uv: not found" in outcome.results[0].output
    # The check never ran.
    assert [call["command"] for call in sandbox.calls] == [
        ["bash", "-c", _RUN_CHECK, "check", "make install"],
    ]
    messages = [_message(item) for item in emitted]
    assert "Check failed: setup" in messages
    assert "Setup failed; checks were not run." not in messages


def _message(item: tuple) -> str | None:
    args, kwargs = item
    return args[1] if len(args) > 1 else kwargs.get("message")


def _progress(item: tuple) -> dict:
    args, kwargs = item
    data = args[2] if len(args) > 2 else kwargs.get("data")
    return data if data and data.get("kind") == "progress" else {}


@pytest.mark.parametrize(
    ("returncode", "state", "final"),
    [(0, "passed", "Check passed: lint"), (1, "failed", "Check failed: lint")],
)
async def test_a_check_reports_its_progress(
    tmp_path: Path, returncode: int, state: str, final: str
) -> None:
    settings = _settings(tmp_path)
    workspace = _workspace(tmp_path)
    sandbox = _RecordingSandbox(settings, [SandboxResult(returncode, "", "", [])])
    emitted = _Emitted()

    await _run_gate(DockerGate(settings, sandbox=sandbox), workspace, emitted.emit)

    # Project-tools preparation is a step of its own; only the check's count here.
    steps = [
        (_message(i), _progress(i).get("state"))
        for i in emitted
        if _progress(i).get("check") == "lint"
    ]
    assert steps == [("Running check: lint", "running"), (final, state)]


@pytest.mark.parametrize(
    ("returncode", "final"),
    [(0, "Prepared project tools"), (1, "Failed to prepare project tools")],
)
async def test_tool_installation_reports_its_progress(
    tmp_path: Path, returncode: int, final: str
) -> None:
    settings = _settings(tmp_path)
    workspace = _workspace(tmp_path)
    (workspace / "mise.toml").write_text('[tools]\nnode = "24"\n', encoding="utf-8")
    sandbox = _RecordingSandbox(settings, [SandboxResult(0, "", "", [])])
    sandbox.install_result = SandboxResult(returncode, "", "", [])
    emitted = _Emitted()

    await _run_gate(DockerGate(settings, sandbox=sandbox), workspace, emitted.emit)

    messages = [_message(item) for item in emitted]
    assert messages.index("Preparing project tools") < messages.index(final)


@pytest.mark.parametrize("command", [None, "make lint"])
async def test_gate_progress_event_shape(tmp_path: Path, command: str | None) -> None:
    emitted = _Emitted()
    gate = DockerGate(_settings(tmp_path), sandbox=None)
    await gate._emit_state(emitted.emit, "lint", "running", command=command)

    ((args, kwargs),) = emitted
    assert (args[0] if args else kwargs["kind"]) == "log"
    data = _progress(emitted[0])
    assert (data["stream"], data["check"], data["state"]) == ("checks", "lint", "running")
    assert data.get("command") == command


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
        [SandboxResult(0, "ok\n", "", [])],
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

    sandbox = _RaisingSandbox(settings, SandboxError("docker was not found"))
    gate = DockerGate(settings, sandbox=sandbox)

    outcome = await gate.run(
        workspace,
        [CheckSpec(name="lint", command="make lint")],
        run_id="run_x",
        emit=_noop_emit,
    )

    assert outcome.passed is False
    assert "docker was not found" in outcome.failures[-1].output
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
            SandboxResult(1, "", "E501 line too long\n", []),
            SandboxResult(0, "ok\n", "", []),
        ],
    )
    gate = DockerGate(settings, sandbox=sandbox)

    first = await _run_gate(gate, workspace, command="make lint")
    assert first.passed is False

    # The agent fixes the original workspace; the first round's pollution
    # never happened there.
    assert sorted(path.name for path in workspace.iterdir()) == ["app.py"]
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")

    second = await _run_gate(gate, workspace, command="make lint")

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
            SandboxResult(0, "+ dep\n", "", []),
            SandboxResult(0, "ok\n", "", []),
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
    assert outcome.unavailable is True
    assert outcome.results[0].name == "docker"
    assert "sidecar" in outcome.results[0].output
    assert sandbox.calls == [], "no check container may run without the daemon"
    dind = _BrokenDind.instances[-1]
    assert dind.stopped


@pytest.mark.parametrize(("code", "seen"), [(0, 0), (3, 3), (125, 1)])
def test_a_check_never_ends_with_dockers_own_exit_code(
    tmp_path: Path, code: int, seen: int
) -> None:
    """A check that uses Docker can fail with 125; that is still its failure."""
    mise = tmp_path / "mise"
    mise.write_text('#!/bin/sh\nshift 2\nexec "$@"\n', encoding="utf-8")
    mise.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", _RUN_CHECK, "check", f"exit {code}"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        check=False,
    )
    assert result.returncode == seen


def test_a_checks_errors_stay_next_to_what_led_to_them(tmp_path: Path) -> None:
    mise = tmp_path / "mise"
    mise.write_text('#!/bin/sh\nshift 2\nexec "$@"\n', encoding="utf-8")
    mise.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", _RUN_CHECK, "check", "echo one; echo two >&2; echo three"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.stdout, result.stderr) == ("one\ntwo\nthree\n", "")
