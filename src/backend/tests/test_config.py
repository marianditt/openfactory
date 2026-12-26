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


def test_the_state_dir_env_moves_every_generated_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # given only the generated-state root env — no per-path overrides
    for name in (
        "OPENFACTORY_STATE_DIR",
        "OPENFACTORY_DB_PATH",
        "OPENFACTORY_DB",
        "OPENFACTORY_WORKSPACES_DIR",
        "OPENFACTORY_WORKSPACES",
        "OPENFACTORY_GIT_DIRS_DIR",
        "OPENFACTORY_MIRRORS_DIR",
        "OPENFACTORY_MIRRORS",
        "OPENFACTORY_AGENTS_DIR",
        "OPENFACTORY_SESSIONS_DIR",
        "OPENFACTORY_PLUGIN_PATH",
        "OPENFACTORY_CHECKPOINTS_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    state = tmp_path / "elsewhere"

    # when the settings load with the state root pointed elsewhere
    monkeypatch.setenv("OPENFACTORY_STATE_DIR", str(state))
    settings = Settings(_env_file=None)

    # then every generated path follows the state root: the variable moves
    # the whole factory, not just the .env file
    assert settings.db_path == state / "data" / "openfactory.db"
    assert settings.workspaces_dir == state / "data" / "workspaces"
    assert settings.git_dirs_dir == state / "data" / "gitdirs"
    assert settings.mirrors_dir == state / "data" / "mirrors"
    assert settings.agents_dir == state / "data" / "agents"
    assert settings.checkpoints_db == state / "data" / "checkpoints.db"
    assert settings.plugin_path == state / "openfactory_plugins"
    assert settings.env_file_path == state / ".env"
    # and nothing is left anchored to the working directory's state tree
    assert paths.STATE_DIR not in settings.db_path.parents
    assert paths.DATA_PATH not in settings.agents_dir.parents


def test_every_mounted_directory_maps_to_its_host_path(tmp_path: Path) -> None:
    """A containerized backend mounts views and sessions from the agents dir."""
    settings = Settings(
        _env_file=None,
        workspaces_dir=tmp_path / "ws",
        agents_dir=tmp_path / "agents",
        host_workspaces_dir=Path("/host/ws"),
        host_agents_dir=Path("/host/agents"),
    )
    assert settings.host_path_for(tmp_path / "ws" / "run") == Path("/host/ws/run")
    assert settings.host_path_for(tmp_path / "agents" / "run" / "tester" / "view") == Path(
        "/host/agents/run/tester/view"
    )
    assert settings.host_path_for(tmp_path / "other") == tmp_path / "other"


@pytest.mark.parametrize(
    ("pinned", "self_image", "expected"),
    [
        (None, None, "openfactory-agent:dev"),
        (None, "ghcr.io/marianditt/openfactory-backend:v4.0.0", "v4.0.0"),
        # What the first install wrote must not hold back later releases.
        ("ghcr.io/marianditt/openfactory-agent:v1.2.15", "x/openfactory-backend:v4.0.0", "v4.0.0"),
        ("openfactory-sandbox:dev", "x/openfactory-backend:v4.0.0", "v4.0.0"),
        ("registry.example/my-agent:7", "x/openfactory-backend:v4.0.0", "registry.example/my-agent:7"),
    ],
)
def test_the_sandbox_images_follow_the_release(
    pinned: str | None, self_image: str | None, expected: str
) -> None:
    settings = Settings(_env_file=None, agent_image=pinned, self_image=self_image)
    assert settings.agent_image.endswith(expected)
    assert settings.checks_image.endswith("dev" if self_image is None else "gate:v4.0.0")
