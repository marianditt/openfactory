from __future__ import annotations

from pathlib import Path

import pytest

from openfactory import gateway


def test_gateway_apply_is_skipped_without_compose_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in (
        "OPENFACTORY_PROJECT_DIR",
        "OPENFACTORY_COMPOSE_FILE",
        "OPENFACTORY_ENV_FILE",
    ):
        monkeypatch.delenv(name, raising=False)

    assert gateway.gateway_recreate_command() is None


def test_gateway_recreate_targets_only_the_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compose = tmp_path / "compose.yaml"
    compose.write_text("services: {}\n", encoding="utf-8")
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("OPENFACTORY_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("OPENFACTORY_COMPOSE_FILE", str(compose))
    monkeypatch.setenv("OPENFACTORY_ENV_FILE", str(env_file))
    monkeypatch.setattr(
        gateway.shutil,
        "which",
        lambda name: "/usr/bin/docker-compose" if name == "docker-compose" else None,
    )

    command = gateway.gateway_recreate_command()

    assert command is not None
    assert command[0] == "/usr/bin/docker-compose"
    assert command[-1] == gateway.GATEWAY_SERVICE
    assert "--no-deps" in command
    assert "--force-recreate" in command
    assert "--project-directory" in command
    assert str(tmp_path) in command


def test_gateway_apply_skips_a_missing_stack_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENFACTORY_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("OPENFACTORY_COMPOSE_FILE", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("OPENFACTORY_ENV_FILE", str(tmp_path / ".env"))

    assert gateway.gateway_recreate_command() is None
