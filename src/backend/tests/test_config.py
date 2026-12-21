"""Settings resolution: container-path aliases, state-dir defaults, and
which .env file wins when both a legacy and a generated one exist.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openfactory.config import Settings


def test_container_paths_resolve_from_their_env_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # given the env a containerized backend runs with (canonical names unset,
    # so the legacy aliases are what the settings see)
    for name in (
        "OPENFACTORY_DB_PATH",
        "OPENFACTORY_WORKSPACES_DIR",
        "OPENFACTORY_MIRRORS_DIR",
        "OPENFACTORY_HOST_WORKSPACES_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENFACTORY_DB", "/data/openfactory.db")
    monkeypatch.setenv("OPENFACTORY_WORKSPACES", "/data/workspaces")
    monkeypatch.setenv("OPENFACTORY_MIRRORS", "/data/mirrors")
    monkeypatch.setenv("OPENFACTORY_HOST_WORKSPACES", "/host/workspaces")

    # when the settings load
    settings = Settings(_env_file=None)

    # then every alias lands where the container expects it
    assert str(settings.db_path) == "/data/openfactory.db"
    assert str(settings.workspaces_dir) == "/data/workspaces"
    assert str(settings.mirrors_dir) == "/data/mirrors"
    assert str(settings.host_workspaces_dir) == "/host/workspaces"

    # and when the canonical name is present too, it wins over its legacy
    # alias (aliases resolve in the canonical-first order they are declared)
    monkeypatch.setenv("OPENFACTORY_DB_PATH", "/data/canonical.db")
    assert str(Settings(_env_file=None).db_path) == "/data/canonical.db"


def test_defaults_live_under_the_state_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    # given a machine with none of the path envs set
    for name in (
        "OPENFACTORY_DB_PATH",
        "OPENFACTORY_DB",
        "OPENFACTORY_WORKSPACES_DIR",
        "OPENFACTORY_WORKSPACES",
        "OPENFACTORY_MIRRORS_DIR",
        "OPENFACTORY_MIRRORS",
        "OPENFACTORY_PLUGIN_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    # when the settings load
    settings = Settings(_env_file=None)

    # then every generated path sits under the state directory
    assert str(settings.db_path) == ".openfactory/data/openfactory.db"
    assert str(settings.workspaces_dir) == ".openfactory/data/workspaces"
    assert str(settings.mirrors_dir) == ".openfactory/data/mirrors"
    assert str(settings.plugin_path) == ".openfactory/openfactory_plugins"


def test_the_generated_env_beats_the_legacy_root_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # given a legacy .env at the root and the generated one under the
    # state directory
    for name in ("OPENFACTORY_DB_PATH", "OPENFACTORY_DB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("OPENFACTORY_DB_PATH=legacy.db\n", encoding="utf-8")
    (tmp_path / ".openfactory").mkdir()
    (tmp_path / ".openfactory" / ".env").write_text(
        "OPENFACTORY_DB_PATH=generated.db\n", encoding="utf-8"
    )

    # when the settings load with both files present
    # then the generated file wins
    assert Settings().db_path == Path("generated.db")
