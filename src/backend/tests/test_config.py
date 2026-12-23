"""Settings resolution: container-path aliases and the state-dir defaults.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openfactory import paths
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

    # then every generated path sits under the project root's state
    # directory — wherever in the tree the process was started from
    assert settings.db_path == paths.DATA_PATH / "openfactory.db"
    assert settings.workspaces_dir == paths.DATA_PATH / "workspaces"
    assert settings.mirrors_dir == paths.DATA_PATH / "mirrors"
    assert settings.plugin_path == paths.PLUGINS_PATH


def test_only_the_state_dirs_env_is_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # given a checkout with a stray root .env and the generated one under
    # the state directory
    for name in ("OPENFACTORY_DB_PATH", "OPENFACTORY_DB"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text("OPENFACTORY_DB_PATH=stray.db\n", encoding="utf-8")
    generated = tmp_path / ".openfactory"
    generated.mkdir()
    (generated / ".env").write_text(
        "OPENFACTORY_DB_PATH=generated.db\n", encoding="utf-8"
    )

    # when the settings load from the generated file
    # then it is read, and a stray root .env is never even consulted
    assert Settings(_env_file=generated / ".env").db_path == Path("generated.db")
    env_files = list(Settings.model_config["env_file"])
    assert env_files == [str(paths.ENV_PATH), "/state/.env"]
    assert all(Path(entry).parent.name == paths.STATE_DIR_NAME for entry in env_files[:1])


def test_every_agent_rides_its_own_model_alias() -> None:
    settings = Settings(_env_file=None)
    # Every agent rides its own-name alias; nothing keeps a historical
    # rides its own name.
    assert settings.model_alias_for("implementer") == "factory/implementer"
    assert settings.model_alias_for("planner") == "factory/planner"
    assert settings.model_alias_for("orchestrator") == "factory/orchestrator"
    assert settings.model_alias_for("tester") == "factory/tester"
    assert settings.model_alias_for("reviewer") == "factory/reviewer"
    # The tester and the reviewer default to the judgment-class preset; the
    # planner and the orchestrator keep their cheap defaults.
    assert settings.tester_model_id == settings.implementer_model_id
    assert settings.reviewer_model_id == settings.implementer_model_id
    assert settings.planner_model_id == "claude-haiku-5-5"
    assert settings.orchestrator_model_id == "claude-haiku-5-5"
    # Unknown agents are rejected loudly, never silently defaulted.
    with pytest.raises(ValueError, match="unknown factory agent"):
        settings.model_alias_for("builder")
    with pytest.raises(ValueError, match="unknown factory agent"):
        settings.model_id_for("builder")


def test_relay_models_follow_the_connector_and_their_envs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # given per-agent env overrides
    monkeypatch.setenv("OPENFACTORY_ZEN_ORCHESTRATOR_MODEL", "kimi-k3")
    monkeypatch.setenv("OPENFACTORY_OPENAI_TESTER_MODEL", "gpt-4o")

    # when the settings load on each connector
    zen = Settings(_env_file=None)
    assert zen.orchestrator_model_id == "kimi-k3"
    assert zen.tester_model_id == "claude-opus-5"
    compat = Settings(
        _env_file=None, model_connector="openai-compatible"
    )
    assert compat.orchestrator_model_id == "gpt-4.1-mini"
    assert compat.tester_model_id == "gpt-4o"
    assert compat.reviewer_model_id == "gpt-4.1"
    assert compat.planner_model_id == "gpt-4.1-mini"
