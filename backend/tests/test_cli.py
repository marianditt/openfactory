from __future__ import annotations

import io
from pathlib import Path

import pytest
from rich.console import Console
from typer.testing import CliRunner

from openfactory import cli


def _run_init(
    monkeypatch: pytest.MonkeyPatch,
    target: Path,
    args: list[str],
    answers: str,
) -> str:
    """Run `openfactory init` and return everything printed to the CLI console."""
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.delenv("OPENFACTORY_OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENFACTORY_GITHUB_TOKEN", raising=False)
    result = CliRunner().invoke(
        cli.app,
        ["init", "--directory", str(target), "--force", *args],
        input=answers,
    )
    assert result.exit_code == 0, result.output
    return buffer.getvalue()


def test_init_explains_where_to_get_opencode_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, ["--real"], "\n\nfixture\n\nsk-test\n\n\n")

    assert "https://opencode.ai/console" in output
    assert "Personal API keys" in output
    assert "OPENCODE_API_KEY" in output
    assert "sk-test" in (target / ".env").read_text(encoding="utf-8")


def test_init_explains_where_to_get_openai_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(
        monkeypatch,
        target,
        ["--real", "--model-connector", "openai-compatible"],
        "\n\nfixture\n\nsk-test\n\n\n",
    )

    assert "platform.openai.com/api-keys" in output
    assert "OPENFACTORY_OPENAI_API_KEY" in output
    assert "sk-test" in (target / ".env").read_text(encoding="utf-8")


def test_init_explains_where_to_get_github_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(
        monkeypatch,
        target,
        [],
        "\n\ngithub\nacme/widgets\n\n\n\nghp-test\n\n\n",
    )

    assert "Fine-grained tokens" in output
    assert "Metadata read" in output
    assert "OPENFACTORY_GITHUB_TOKEN" in output
    assert "ghp-test" in (target / ".env").read_text(encoding="utf-8")
