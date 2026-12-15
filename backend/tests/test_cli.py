from __future__ import annotations

import io
import subprocess
from pathlib import Path

import httpx
import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from openfactory import cli


def _fake_stack(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Point `up` at a minimal checkout whose Compose file it can copy."""
    source = tmp_path / "checkout"
    (source / "backend").mkdir(parents=True, exist_ok=True)
    (source / "backend" / "Dockerfile").write_text("", encoding="utf-8")
    (source / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_stack_root", lambda: source)
    return source


def _run_up(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    args: list[str] | None = None,
) -> tuple[object, list[list[str]], dict[str, str]]:
    """Run `openfactory up` with Docker and side effects stubbed out."""
    _fake_stack(monkeypatch, tmp_path)
    calls: list[list[str]] = []
    envs: dict[str, str] = {}

    def compose(args_: list[str], **kwargs: object) -> int:
        calls.append(args_)
        env = kwargs.get("env")
        if isinstance(env, dict):
            envs.update(env)
        return 0

    monkeypatch.setattr(cli, "_compose", compose)
    monkeypatch.setattr(cli, "_ensure_sandbox_image", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_preflight_registry", lambda *a, **k: None)
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli.app, ["up", *list(args or [])])
    return result, calls, envs


def test_up_bootstraps_a_disconnected_factory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, calls, _ = _run_up(monkeypatch, tmp_path)

    assert result.exit_code == 0, result.output
    state = tmp_path / ".openfactory"
    manifest = (state / "openfactory.yaml").read_text(encoding="utf-8")
    env = (state / ".env").read_text(encoding="utf-8")

    # One predefined agent, renamed from builder to implementer.
    assert "implementer:" in manifest
    assert "builder:" not in manifest
    # It boots disconnected: no repository and no runtime credential.
    assert "default: null" in manifest
    assert "OPENCODE_API_KEY=\n" in env
    assert "OPENFACTORY_GITHUB_TOKEN=\n" in env
    assert calls and calls[0][:1] == ["up"]
    assert "-d" in calls[0]


def test_up_is_idempotent_and_preserves_cockpit_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _run_up(monkeypatch, tmp_path)
    env_path = tmp_path / ".openfactory" / ".env"
    env_path.write_text(
        env_path.read_text(encoding="utf-8").replace(
            "OPENCODE_API_KEY=\n", "OPENCODE_API_KEY=sk-from-cockpit\n"
        ),
        encoding="utf-8",
    )

    result, _, _ = _run_up(monkeypatch, tmp_path)

    assert result.exit_code == 0, result.output
    # A restart must not revert a cockpit-entered credential.
    assert "OPENCODE_API_KEY=sk-from-cockpit" in env_path.read_text(encoding="utf-8")
    assert not (tmp_path / "openfactory.yaml").exists()


def test_up_bootstraps_from_the_current_directory_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project = tmp_path / "Acme Widgets"
    project.mkdir()
    _run_up(monkeypatch, project)

    manifest = (project / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "name: acme-widgets" in manifest


def test_up_rejects_a_manifest_with_the_wrong_version(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _fake_stack(monkeypatch, tmp_path)
    state = tmp_path / ".openfactory"
    state.mkdir()
    (state / "openfactory.yaml").write_text(
        "apiVersion: something/else\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)

    result = CliRunner().invoke(cli.app, ["up"])

    assert result.exit_code == 1
    assert "apiVersion" in result.output


def test_up_refreshes_the_generated_compose_stack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "checkout"
    (source / "backend").mkdir(parents=True, exist_ok=True)
    (source / "backend" / "Dockerfile").write_text("", encoding="utf-8")
    (source / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    target = tmp_path / "project"
    state = target / ".openfactory"
    state.mkdir(parents=True)
    (state / "compose.yaml").write_text("services: {stale: {}}\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_stack_root", lambda: source)

    assert cli._ensure_stack_files(target) == source
    assert (state / "compose.yaml").read_text(encoding="utf-8") == "services: {}\n"


def test_state_dir_writable_probe(tmp_path: Path) -> None:
    assert cli._state_dir_writable(tmp_path / "fresh") is True

    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        assert cli._state_dir_writable(locked) is False
    finally:
        locked.chmod(0o755)


def test_ensure_state_dir_precreates_bind_paths(tmp_path: Path) -> None:
    cli._ensure_state_dir(tmp_path)
    # Docker auto-creates missing bind-mount paths as root; OpenFactory must
    # own them first.
    assert (tmp_path / ".openfactory" / "data" / "postgres").is_dir()


def test_ensure_state_dir_exits_with_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path / ".openfactory"
    locked.mkdir()
    locked.chmod(0o555)
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    try:
        with pytest.raises(typer.Exit) as exit_info:
            cli._ensure_state_dir(tmp_path)
        assert exit_info.value.exit_code == 1
        assert "sudo chown" in buffer.getvalue()
    finally:
        locked.chmod(0o755)


def test_reset_reports_undeletable_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / ".openfactory"
    (state / "data").mkdir(parents=True)
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    state.chmod(0o555)
    monkeypatch.chdir(tmp_path)
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(cli, "_docker_cleanup", lambda *args, **kwargs: None)
    try:
        with pytest.raises(typer.Exit) as exit_info:
            cli.reset(force=True)
        assert exit_info.value.exit_code == 1
        assert "sudo rm -rf .openfactory" in buffer.getvalue()
    finally:
        state.chmod(0o755)


def test_reset_removes_generated_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _run_up(monkeypatch, tmp_path)
    state = tmp_path / ".openfactory"
    (state / "data").mkdir(parents=True, exist_ok=True)
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))

    result = CliRunner().invoke(cli.app, ["reset", "--force"])

    assert result.exit_code == 0
    assert not state.exists()


def test_reset_can_keep_runtime_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _run_up(monkeypatch, tmp_path)
    state = tmp_path / ".openfactory"
    (state / "data").mkdir(parents=True, exist_ok=True)
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))

    result = CliRunner().invoke(cli.app, ["reset", "--force", "--keep-data", "--no-docker"])

    assert result.exit_code == 0
    assert (state / "data" / "run.db").is_file()
    assert not (state / "openfactory.yaml").exists()
    assert not (state / ".env").exists()


def test_reset_cleans_docker_artifacts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _run_up(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)

    calls: list[list[str]] = []

    def fake_run(command, *, cwd=None, env=None, timeout=60):
        calls.append(list(command))
        # compose down, network rm, image rm, volume ls/rm
        if command[:3] == ["/usr/bin/docker", "ps", "-aq"]:
            return subprocess.CompletedProcess(command, 0, "abc123\n", "")
        if command[:3] == ["/usr/bin/docker", "volume", "ls"]:
            return subprocess.CompletedProcess(command, 0, "openfactory_pgdata\n", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(cli, "_run_cmd", fake_run)

    result = CliRunner().invoke(cli.app, ["reset", "--force"])

    assert result.exit_code == 0
    assert not (tmp_path / ".openfactory").exists()
    joined = [" ".join(c) for c in calls]
    assert any("compose" in c and "down" in c and "--volumes" in c and "--rmi" in c and "all" in c for c in joined)
    assert any("ps -aq --filter label=openfactory.managed=true" in c for c in joined)
    assert any("rm -f abc123" in c for c in joined)
    assert any("network rm openfactory-sandbox" in c for c in joined)
    assert any("image rm -f openfactory-sandbox:dev" in c for c in joined)
    assert any("volume rm -f openfactory_pgdata" in c for c in joined)


def test_reset_stops_the_stack_even_without_generated_compose(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Reset must shut down running containers after state was already deleted."""
    source = _fake_stack(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))
    monkeypatch.setattr(
        cli.shutil,
        "which",
        lambda name: "/usr/bin/docker" if name == "docker" else None,
    )
    monkeypatch.setattr(cli, "_discover_compose_project", lambda target: "marian")
    calls: list[list[str]] = []

    def fake_run(command, *, cwd=None, env=None, timeout=60):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(cli, "_run_cmd", fake_run)

    result = CliRunner().invoke(cli.app, ["reset", "--force"])

    assert result.exit_code == 0, result.output
    joined = [" ".join(call) for call in calls]
    assert any(
        "compose" in call
        and "-p marian" in call
        and f"-f {source / 'compose.yaml'}" in call
        and "down" in call
        and "--rmi all" in call
        for call in joined
    )


def test_up_rebuilds_the_sandbox_image_a_reset_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Up restores the local sandbox image that reset prunes."""
    source = tmp_path / "checkout"
    context = source / "docker" / "sandbox"
    context.mkdir(parents=True)
    (context / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (source / "backend").mkdir()
    (source / "backend" / "Dockerfile").write_text("", encoding="utf-8")
    (source / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    target = tmp_path / "project"
    target.mkdir()
    monkeypatch.chdir(target)
    monkeypatch.setattr(cli, "_stack_root", lambda: source)
    monkeypatch.setattr(cli, "_compose", lambda *args, **kwargs: 0)
    monkeypatch.setattr(cli, "_preflight_registry", lambda *args, **kwargs: None)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(cli.subprocess, "run", fake_run)

    result = CliRunner().invoke(cli.app, ["up"])

    assert result.exit_code == 0, result.output
    assert any(
        call[:2] == ["docker", "build"]
        and "-t" in call
        and "openfactory-sandbox:dev" in call
        and str(context) in call
        for call in calls
    )


def test_reset_keep_data_skips_docker_volume_removal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _run_up(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))
    monkeypatch.setattr(cli.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None)

    calls: list[list[str]] = []

    def fake_run(command, *, cwd=None, env=None, timeout=60):
        calls.append(list(command))
        if command[:3] == ["/usr/bin/docker", "ps", "-aq"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(cli, "_run_cmd", fake_run)

    result = CliRunner().invoke(cli.app, ["reset", "--force", "--keep-data"])

    assert result.exit_code == 0
    assert (tmp_path / ".openfactory" / "data" / "run.db").exists() is False  # no data created in this test
    joined = [" ".join(c) for c in calls]
    assert any("compose" in c and "down" in c and "--rmi" in c for c in joined)
    assert not any("compose" in c and "down" in c and "--volumes" in c for c in joined)
    assert not any(c.startswith("/usr/bin/docker volume rm") for c in joined)


def test_render_agent_skills_writes_custom_skills(tmp_path: Path) -> None:
    from openfactory.manifest import AgentConfig, Manifest

    manifest = Manifest(
        agents={
            "implementer": AgentConfig(skill="# Be terse\n\nDo the task.\n"),
            "reviewer": AgentConfig(skill="# Reviewer skill\n\nBe strict.\n"),
        }
    )

    written = cli._render_agent_skills(manifest, tmp_path)

    assert [path.relative_to(tmp_path).as_posix() for path in written] == [
        ".openfactory/skills/implementer/SKILL.md",
        ".openfactory/skills/reviewer/SKILL.md",
        # The manifest validator adds the planner's default entry, so its
        # skill renders too — `up` must not need operator action for it.
        ".openfactory/skills/planner/SKILL.md",
    ]
    implementer = (tmp_path / ".openfactory" / "skills" / "implementer" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert implementer.startswith("# Be terse")
    assert implementer.endswith("\n")


def test_compose_base_reads_the_generated_env_file(tmp_path: Path) -> None:
    state = tmp_path / ".openfactory"
    state.mkdir()
    (state / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    assert "--env-file" not in cli._compose_base(tmp_path)

    (state / ".env").write_text("X=1\n", encoding="utf-8")
    base = cli._compose_base(tmp_path)
    assert "--env-file" in base
    assert str(state / ".env") in base


class _FakeClient:
    def __init__(self, responses: dict[str, httpx.Response]) -> None:
        self.responses = responses

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        response = self.responses[url]
        # httpx >= 0.28 requires a request on the response for raise_for_status;
        # canned responses do not get one otherwise.
        response.request = httpx.Request("GET", url)
        return response

    def post(self, url: str, **kwargs: object) -> httpx.Response:
        response = self.responses[url]
        response.request = httpx.Request("POST", url)
        return response


def test_verify_model_reports_free_quota_as_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://opencode.test/models": httpx.Response(
            200, json={"data": [{"id": "big-pickle"}]}
        ),
        "https://opencode.test/chat/completions": httpx.Response(
            429, json={"error": {"message": "free usage limit reached"}}
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_model("https://opencode.test", "big-pickle")

    assert check.level == "warn"
    assert check.ok is True
    assert "free usage limit" in check.detail
    assert "big-pickle" in check.models


def test_verify_model_rejects_an_unknown_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://opencode.test/models": httpx.Response(
            200, json={"data": [{"id": "other-model"}]}
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_model("https://opencode.test", "big-pickle")

    assert check.level == "fail"
    assert "not offered" in check.detail


def test_verify_gateway_reports_a_broken_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "http://localhost:4000/v1/chat/completions": httpx.Response(200, json={}),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))
    level, detail = cli._verify_gateway("http://localhost:4000", "master", "coder")
    assert level == "ok"
    assert "answered" in detail

    responses = {
        "http://localhost:4000/v1/chat/completions": httpx.Response(
            401,
            json={"error": {"message": "The api_key client option must be set"}},
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))
    level, detail = cli._verify_gateway("http://localhost:4000", "", "coder")
    assert level == "fail"
    assert "api_key client option" in detail


def test_verify_github_requires_push_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://api.github.test/user": httpx.Response(200, json={"login": "acme"}),
        "https://api.github.test/repos/acme/widgets": httpx.Response(
            200,
            json={"private": True, "permissions": {"pull": True, "push": False}},
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_github(
        "acme/widgets", "token", api_url="https://api.github.test"
    )

    assert check.level == "fail"
    assert "cannot push" in check.detail


def test_verify_github_accepts_a_pushable_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://api.github.test/user": httpx.Response(200, json={"login": "acme"}),
        "https://api.github.test/repos/acme/widgets": httpx.Response(
            200,
            json={"private": False, "permissions": {"pull": True, "push": True}},
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_github(
        "acme/widgets", "token", api_url="https://api.github.test"
    )

    assert check.level == "ok"
    assert "can push" in check.detail


def test_up_explains_stale_registry_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(
        cli, "_registry_images", lambda cwd, env: ["ghcr.io/berriai/litellm:main-stable"]
    )
    monkeypatch.setattr(cli, "_local_image_exists", lambda image: False)
    monkeypatch.setattr(cli, "_registry_denies", lambda image: True)

    with pytest.raises(typer.Exit):
        cli._preflight_registry(tmp_path, {})

    output = buffer.getvalue()
    assert "Docker registry access denied" in output
    assert "docker logout ghcr.io" in output
    assert "docker login ghcr.io" in output


def test_up_preflight_skips_cached_images(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_registry_images", lambda cwd, env: ["ghcr.io/acme/tool:1"])
    monkeypatch.setattr(cli, "_local_image_exists", lambda image: True)
    monkeypatch.setattr(
        cli, "_registry_denies", lambda image: pytest.fail("should not hit the registry")
    )

    cli._preflight_registry(tmp_path, {})


def _cancel_responses(
    monkeypatch: pytest.MonkeyPatch, responses: dict[str, httpx.Response]
) -> io.StringIO:
    """Point the CLI's HTTP client at canned responses and capture its output."""
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))
    return buffer


def test_cancel_command_targets_every_active_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {
        f"{base}/api/runs": httpx.Response(
            200,
            json=[
                {"id": "run_a", "status": "running"},
                {"id": "run_b", "status": "needs_input"},
                {"id": "run_c", "status": "succeeded"},
            ],
        ),
        f"{base}/api/runs/run_a/cancel": httpx.Response(
            202, json={"id": "run_a", "status": "running", "cancel_requested": True}
        ),
        f"{base}/api/runs/run_b/cancel": httpx.Response(
            202, json={"id": "run_b", "status": "cancelled", "cancel_requested": False}
        ),
    }
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel"])

    assert result.exit_code == 0
    output = buffer.getvalue()
    assert "stopping" in output
    assert "run_a" in output
    assert "run_b — cancelled" in output
    # The finished run is never asked to stop: the fake client raises on any
    # URL it was not given, and a run_c cancellation was not.
    assert "run_c" not in output


def test_cancel_command_with_no_active_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {f"{base}/api/runs": httpx.Response(200, json=[])}
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel"])

    assert result.exit_code == 0
    assert "No active runs" in buffer.getvalue()


def test_cancel_command_reports_an_immediate_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {
        f"{base}/api/runs/run_a/cancel": httpx.Response(
            202, json={"id": "run_a", "status": "cancelled", "cancel_requested": False}
        )
    }
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel", "run_a"])

    assert result.exit_code == 0
    assert "run_a — cancelled" in buffer.getvalue()


def test_cancel_command_fails_on_an_unknown_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {
        f"{base}/api/runs/run_missing/cancel": httpx.Response(
            404, json={"detail": "run not found"}
        )
    }
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel", "run_missing"])

    assert result.exit_code == 1
    assert "was not found" in buffer.getvalue()


def test_cancel_command_requires_the_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))

    class _UnreachableClient:
        def __enter__(self) -> _UnreachableClient:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def get(self, url: str, **kwargs: object) -> httpx.Response:
            raise httpx.ConnectError("backend down", request=httpx.Request("GET", url))

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _UnreachableClient())

    result = CliRunner().invoke(cli.app, ["cancel"])

    assert result.exit_code == 1
    assert "could not reach the backend" in buffer.getvalue()
