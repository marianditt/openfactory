from pathlib import Path

from openfactory.checks import (
    PRECOMMIT,
    PREPUSH,
    DockerGate,
    discover_checks,
    resolve_checks,
)
from openfactory.config import Settings
from openfactory.models import CheckSpec
from openfactory.sandbox.docker import SandboxResult


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        _env_file=None,
        agents_dir=tmp_path / "agents",
        workspaces_dir=tmp_path / "workspaces",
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


def test_static_command_becomes_a_named_precommit_check(tmp_path: Path) -> None:
    settings = _settings(tmp_path, static_check_command="make lint")
    specs = resolve_checks(settings, tmp_path, PRECOMMIT)
    assert [spec.name for spec in specs] == ["static"]
    assert specs[0].command == "make lint"
    # The simple command only gates commits, not the push.
    assert resolve_checks(settings, tmp_path, PREPUSH) == []


def test_manual_checks_override_discovery_by_name(tmp_path: Path) -> None:
    (tmp_path / "ruff.toml").write_text("line-length = 100\n", encoding="utf-8")
    settings = _settings(
        tmp_path,
        checks_auto=True,
        checks=[CheckSpec(name="ruff-lint", command="./run-lint.sh")],
    )

    specs = resolve_checks(settings, tmp_path, PRECOMMIT)

    by_name = {spec.name: spec for spec in specs}
    # The human's correction wins over the discovered command…
    assert by_name["ruff-lint"].command == "./run-lint.sh"
    # …while the rest of the discovery is kept.
    assert by_name["ruff-format"].command == "ruff format --check ."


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
        workspace,
        command,
        *,
        run_id,
        on_line=None,
        llm_key=None,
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
                "llm_key": llm_key,
                "name": name,
            }
        )
        return self.results.pop(0)


async def test_docker_gate_runs_all_checks_and_builds_a_report(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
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
        tmp_path,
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
    assert call["llm_key"] is None
    assert call["labels"] == {"openfactory.role": "gate"}
    assert call["name"].startswith("openfactory-gate-run_x-format-")


async def test_docker_gate_reports_a_sandbox_error_as_a_failure(tmp_path: Path) -> None:
    from openfactory.sandbox import SandboxError

    settings = _settings(tmp_path)

    class _BrokenSandbox(_RecordingSandbox):
        async def run(self, *args, **kwargs):
            raise SandboxError("docker was not found")

    gate = DockerGate(settings, sandbox=_BrokenSandbox(settings, []))

    async def emit(*args, **kwargs):
        return None

    outcome = await gate.run(
        tmp_path, [CheckSpec(name="lint", command="ruff check .")], run_id="run_x", emit=emit
    )
    assert outcome.passed is False
    assert "docker was not found" in outcome.report


async def test_docker_gate_runs_setup_once_before_checks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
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
        tmp_path,
        [
            CheckSpec(name="lint", command="ruff check ."),
            CheckSpec(name="test", command="pytest"),
        ],
        run_id="run_x",
        emit=emit,
        setup_command="make install",
    )

    assert outcome.passed is True
    # Setup runs in its own container; installed files persist in the mounted
    # workspace, and the check commands stay clean (no setup noise mixed in).
    assert [call["command"] for call in sandbox.calls] == [
        ["bash", "-lc", "make install"],
        ["bash", "-lc", "ruff check ."],
        ["bash", "-lc", "pytest"],
    ]
    assert any("Running checks setup" in str(item) for item in emitted)
    assert any("Setup finished." in str(item) for item in emitted)


async def test_docker_gate_setup_failure_skips_checks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    sandbox = _RecordingSandbox(
        settings,
        [SandboxResult(1, "", "uv: not found\n", ["bash", "-lc", "make install"])],
    )
    gate = DockerGate(settings, sandbox=sandbox)

    async def emit(*args, **kwargs):
        return None

    outcome = await gate.run(
        tmp_path,
        [CheckSpec(name="lint", command="ruff check .")],
        run_id="run_x",
        emit=emit,
        setup_command="make install",
    )

    assert outcome.passed is False
    assert [result.name for result in outcome.results] == ["setup"]
    assert "uv: not found" in outcome.report
    # The check never ran.
    assert [call["command"] for call in sandbox.calls] == [
        ["bash", "-lc", "make install"],
    ]
