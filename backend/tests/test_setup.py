from __future__ import annotations

from pathlib import Path

import pytest

from openfactory import setup
from openfactory.config import Settings
from openfactory.models import (
    ModelPreflight,
    SetupRepositoryUpdate,
    SetupRuntimeUpdate,
)
from openfactory.store import Store


def _settings(tmp_path: Path) -> Settings:
    settings = Settings(
        _env_file=None,
        state_dir=tmp_path / "state",
        db_path=tmp_path / "state" / "openfactory.db",
        opencode_api_key=None,
        openai_api_key=None,
        github_token=None,
        repo_default=None,
        model_connector="opencode-zen",
    )
    settings.ensure_dirs()
    return settings


async def _store(settings: Settings) -> Store:
    store = Store(settings.db_path)
    await store.init()
    return store


async def test_factory_boots_disconnected(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    readiness = setup.factory_readiness(settings)
    assert readiness.ready is False
    assert set(readiness.missing) == {"agent_runtime", "repository"}
    assert readiness.runtime_connected is False
    assert readiness.repo_connected is False


async def test_connect_runtime_persists_secret_and_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)

    async def ok(settings_: Settings, model: str, **kwargs: object) -> ModelPreflight:
        assert model == settings_.coder_model_id
        return ModelPreflight(model=model, ok=True, reason="ok", message="ok")

    monkeypatch.setattr(setup, "preflight_model", ok)
    applied: list[bool] = []

    async def record_apply(settings_: Settings) -> bool:
        applied.append(True)
        return True

    monkeypatch.setattr(setup, "apply_runtime_credentials", record_apply)

    readiness = await setup.connect_runtime(
        settings, store, SetupRuntimeUpdate(provider="opencode", api_key="sk-live")
    )

    assert readiness.runtime_connected is True
    assert "repository" in readiness.missing
    assert readiness.ready is False
    # The operator expects the credential to work immediately, not after a
    # full-stack restart.
    assert applied == [True]
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENCODE_API_KEY=sk-live" in env
    # The secret is write-only: no readiness/config model carries it back.
    assert "sk-live" not in readiness.model_dump_json()
    stored = await store.get_factory_settings()
    assert stored[setup.KEY_AGENT_RUNTIME] == "opencode"
    assert all("sk-live" not in value for value in stored.values())


async def test_connect_runtime_rejects_a_failing_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)

    async def reject(settings_: Settings, model: str, **kwargs: object) -> ModelPreflight:
        return ModelPreflight(
            model=model, ok=False, reason="unauthorized", message="invalid key"
        )

    monkeypatch.setattr(setup, "preflight_model", reject)

    with pytest.raises(setup.SetupError, match="invalid key"):
        await setup.connect_runtime(
            settings, store, SetupRuntimeUpdate(provider="opencode", api_key="bad")
        )

    assert settings.opencode_api_key is None
    assert not (tmp_path / "state" / ".env").exists()


async def test_connect_runtime_rejects_an_unavailable_provider(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)

    with pytest.raises(setup.SetupError):
        await setup.connect_runtime(
            settings,
            store,
            SetupRuntimeUpdate(provider="claude-code", api_key="sk-live"),
        )


async def test_connect_repository_requires_a_github_token(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)

    with pytest.raises(setup.SetupError, match="token is required"):
        await setup.connect_repository(
            settings,
            store,
            SetupRepositoryUpdate(connector="github", repo="acme/widgets", token=None),
        )


async def test_connect_and_disconnect_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    settings.opencode_api_key = "sk-live"
    store = await _store(settings)

    async def validate(repo: str, token: str, api_url: str) -> tuple[str, str]:
        assert token == "ghp-token"
        return repo, "can push"

    monkeypatch.setattr(setup, "_validate_github", validate)

    readiness = await setup.connect_repository(
        settings,
        store,
        SetupRepositoryUpdate(
            connector="github", repo="acme/widgets", branch="main", token="ghp-token"
        ),
    )

    assert readiness.repo_connected is True
    assert readiness.ready is True
    assert settings.repo_default == "acme/widgets"
    assert settings.repo_default_branch == "main"
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_GITHUB_TOKEN=ghp-token" in env
    stored = await store.get_factory_settings()
    assert stored[setup.KEY_REPO_DEFAULT] == "acme/widgets"

    readiness = await setup.disconnect_repository(settings, store)
    assert readiness.repo_connected is False
    assert readiness.ready is False
    assert settings.repo_default is None
    assert settings.github_token is None
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_GITHUB_TOKEN=\n" in env


async def test_hydrate_adopts_an_existing_manifest_install(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.opencode_api_key = "sk-live"
    settings.repo_default = "acme/widgets"
    settings.github_token = "ghp-token"
    store = await _store(settings)

    await setup.hydrate_factory_settings(settings, store)
    assert setup.factory_readiness(settings).ready is True

    # A second boot reads the database as the authority.
    settings.repo_default = None
    await setup.hydrate_factory_settings(settings, store)
    assert settings.repo_default == "acme/widgets"
    assert setup.factory_readiness(settings).ready is True


async def test_hydrate_restores_a_previous_disconnect(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)
    await store.set_factory_settings(
        {setup.KEY_REPO_DEFAULT: "", setup.KEY_AGENT_RUNTIME: "opencode"}
    )

    settings.repo_default = "acme/widgets"
    await setup.hydrate_factory_settings(settings, store)

    assert settings.repo_default is None
