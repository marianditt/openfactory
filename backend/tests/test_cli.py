from __future__ import annotations

import io
from pathlib import Path

import httpx
import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from openfactory import cli


def _run_init(
    monkeypatch: pytest.MonkeyPatch,
    target: Path,
    args: list[str],
    answers: str,
    env: dict[str, str] | None = None,
    *,
    model_check: cli._Check | None = None,
    github_check: cli._Check | None = None,
) -> str:
    """Run `openfactory init` and return everything printed to the CLI console."""
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(cli, "_interactive", lambda: False)
    if model_check is not None:
        monkeypatch.setattr(cli, "_verify_model", lambda *a, **k: model_check)
    else:
        monkeypatch.setattr(
            cli, "_verify_model", lambda *a, **k: cli._Check("ok", "stubbed model")
        )
    if github_check is not None:
        monkeypatch.setattr(cli, "_verify_github", lambda *a, **k: github_check)
    else:
        monkeypatch.setattr(
            cli, "_verify_github", lambda *a, **k: cli._Check("ok", "stubbed github")
        )
    for name in (
        "OPENCODE_API_KEY",
        "OPENFACTORY_OPENAI_API_KEY",
        "OPENFACTORY_GITHUB_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    result = CliRunner().invoke(
        cli.app,
        ["init", "--directory", str(target), "--force", *args],
        input=answers,
    )
    assert result.exit_code == 0, result.output
    return buffer.getvalue()


def test_init_uses_keyless_free_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n3\n1\n1\n2\n1\n1\n")

    assert "OpenCode free" in output
    assert "no key" in output.lower()
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: opencode-free" in manifest
    assert "big-pickle" in manifest
    assert "fake" not in manifest
    env = (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    assert "OPENCODE_API_KEY=\n" in env
    assert "OPENFACTORY_GITHUB_TOKEN=\n" in env
    assert not (target / "openfactory.yaml").exists()
    assert not (target / ".env").exists()


def test_init_explains_where_to_get_opencode_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n1\n1\n1\nsk-test\n2\n1\n1\n")

    assert "https://opencode.ai/console" in output
    assert "Personal API keys" in output
    assert "OPENCODE_API_KEY" in output
    assert "sk-test" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: opencode-go" in manifest
    assert "https://opencode.ai/inference/go/openai/v1" in manifest


def test_init_without_a_key_falls_back_to_free_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n2\n1\n1\n\n2\n1\n1\n")

    assert "Falling back to free models" in output
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: opencode-free" in manifest
    assert "OPENCODE_API_KEY=\n" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")


def test_init_explains_where_to_get_openai_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n4\n2\n1\n1\nsk-test\n2\n1\n1\n")

    assert "platform.openai.com/api-keys" in output
    assert "OPENFACTORY_OPENAI_API_KEY" in output
    assert "sk-test" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")


def test_init_records_entered_key_when_env_var_is_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(
        monkeypatch,
        target,
        [],
        "\n1\n1\n1\nsk-entered\n2\n1\n1\n",
        env={"OPENCODE_API_KEY": ""},
    )

    assert "sk-entered" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")


def test_init_can_use_local_ollama_without_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_ollama_models", lambda: ["qwen2.5-coder:7b"])
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n4\n1\n1\n1\n2\n1\n1\n")

    env = (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_OPENAI_API_KEY=not-needed" in env
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: openai-compatible" in manifest
    assert "fake" not in manifest
    assert "http://localhost:11434/v1" in manifest
    assert "qwen2.5-coder:7b" in manifest


def test_init_explains_where_to_get_github_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_github_repo_from_git", lambda cwd: "acme/widgets")
    monkeypatch.setattr(cli, "_current_branch", lambda cwd: "main")
    target = tmp_path / "project"
    output = _run_init(
        monkeypatch, target, [], "\n3\n1\n1\n1\n1\n1\nghp-test\n1\n1\n1\n"
    )

    assert "Fine-grained tokens" in output
    assert "Metadata read" in output
    assert "OPENFACTORY_GITHUB_TOKEN" in output
    assert "ghp-test" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: github" in manifest
    assert "default: acme/widgets" in manifest


def test_init_never_offers_demo_or_fixture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n3\n1\n1\n2\n1\n1\n")

    lowered = output.lower()
    assert "demo agent" not in lowered
    assert "demo repository" not in lowered
    assert "fixture" not in lowered


def test_init_continues_when_a_check_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(
        monkeypatch,
        target,
        [],
        "\n3\n1\n1\n2\n1\n1\n",
        model_check=cli._Check("fail", "unreachable"),
    )

    assert "not verified" in output
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: opencode-free" in manifest


def test_init_writes_stack_files_under_openfactory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n3\n1\n1\n2\n1\n1\n")

    state = target / ".openfactory"
    assert (state / "openfactory.yaml").is_file()
    assert (state / ".env").is_file()
    assert (state / "docker" / "litellm" / "config.yaml").is_file()
    assert (state / "openfactory_plugins" / "README.md").is_file()
    assert (state / "compose.yaml").is_file()
    assert not (target / "compose.yaml").exists()
    assert not (target / "docker").exists()
    assert not (target / "openfactory_plugins").exists()


def test_up_refreshes_the_generated_compose_stack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "checkout"
    (source / "backend").mkdir(parents=True)
    (source / "backend" / "Dockerfile").write_text("", encoding="utf-8")
    (source / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    target = tmp_path / "project"
    state = target / ".openfactory"
    state.mkdir(parents=True)
    (state / "compose.yaml").write_text("services: {stale: {}}\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_stack_root", lambda: source)

    assert cli._ensure_stack_files(target) == source
    assert (state / "compose.yaml").read_text(encoding="utf-8") == "services: {}\n"


def test_reset_removes_generated_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n3\n1\n1\n2\n1\n1\n")
    state = target / ".openfactory"
    (state / "data").mkdir()
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    monkeypatch.chdir(target)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))

    result = CliRunner().invoke(cli.app, ["reset", "--force"])

    assert result.exit_code == 0
    assert not state.exists()


def test_reset_can_keep_runtime_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n3\n1\n1\n2\n1\n1\n")
    state = target / ".openfactory"
    (state / "data").mkdir()
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    monkeypatch.chdir(target)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))

    result = CliRunner().invoke(cli.app, ["reset", "--force", "--keep-data"])

    assert result.exit_code == 0
    assert (state / "data" / "run.db").is_file()
    assert not (state / "openfactory.yaml").exists()
    assert not (state / ".env").exists()


class _FakeClient:
    def __init__(self, responses: dict[str, httpx.Response]) -> None:
        self.responses = responses

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        return self.responses[url]

    def post(self, url: str, **kwargs: object) -> httpx.Response:
        return self.responses[url]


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
