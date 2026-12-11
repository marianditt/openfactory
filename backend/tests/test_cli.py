from __future__ import annotations

import io
from pathlib import Path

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
) -> str:
    """Run `openfactory init` and return everything printed to the CLI console."""
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(cli, "_interactive", lambda: False)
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


def test_init_starts_without_any_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n1\n1\n1\n1\n")

    assert "Starting without a key is supported" in output
    assert "Built-in demo agent" in output
    manifest = (target / "openfactory.yaml").read_text(encoding="utf-8")
    assert "fake: true" in manifest
    assert "connector: fixture" in manifest
    env = (target / ".env").read_text(encoding="utf-8")
    assert "OPENCODE_API_KEY=" in env
    assert "OPENFACTORY_GITHUB_TOKEN=" in env


def test_init_explains_where_to_get_opencode_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n2\nsk-test\n1\n1\n1\n")

    assert "https://opencode.ai/console" in output
    assert "Personal API keys" in output
    assert "OPENCODE_API_KEY" in output
    assert "sk-test" in (target / ".env").read_text(encoding="utf-8")
    manifest = (target / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: opencode-go" in manifest
    assert "https://opencode.ai/inference/go/v1" in manifest


def test_init_without_a_key_falls_back_to_demo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n2\n\n1\n1\n1\n")

    assert "No key entered - using the demo agent" in output
    manifest = (target / "openfactory.yaml").read_text(encoding="utf-8")
    assert "fake: true" in manifest
    assert "OPENCODE_API_KEY=\n" in (target / ".env").read_text(encoding="utf-8")


def test_init_explains_where_to_get_openai_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n4\n2\n\n\nsk-test\n1\n1\n1\n")

    assert "platform.openai.com/api-keys" in output
    assert "OPENFACTORY_OPENAI_API_KEY" in output
    assert "sk-test" in (target / ".env").read_text(encoding="utf-8")


def test_init_records_entered_key_when_env_var_is_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(
        monkeypatch,
        target,
        [],
        "\n2\nsk-entered\n1\n1\n1\n",
        env={"OPENCODE_API_KEY": ""},
    )

    assert "sk-entered" in (target / ".env").read_text(encoding="utf-8")


def test_init_can_use_local_ollama_without_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_ollama_models", lambda: ["qwen2.5-coder:7b"])
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n4\n1\n1\n1\n1\n1\n1\n")

    env = (target / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_OPENAI_API_KEY=not-needed" in env
    manifest = (target / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: openai-compatible" in manifest
    assert "fake: false" in manifest
    assert "http://localhost:11434/v1" in manifest
    assert "qwen2.5-coder:7b" in manifest


def test_init_explains_where_to_get_github_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_github_repo_from_git", lambda cwd: "acme/widgets")
    monkeypatch.setattr(cli, "_current_branch", lambda cwd: "main")
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n1\n2\n1\n1\nghp-test\n1\n1\n1\n")

    assert "Fine-grained tokens" in output
    assert "Metadata read" in output
    assert "OPENFACTORY_GITHUB_TOKEN" in output
    assert "ghp-test" in (target / ".env").read_text(encoding="utf-8")
    manifest = (target / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: github" in manifest
    assert "default: acme/widgets" in manifest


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
