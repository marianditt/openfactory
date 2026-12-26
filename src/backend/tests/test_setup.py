from __future__ import annotations

from pathlib import Path

import pytest

from openfactory import setup
from openfactory.config import Settings
from openfactory.models import SetupRepositoryUpdate
from openfactory.store import Store


def _settings(tmp_path: Path) -> Settings:
    settings = Settings(
        _env_file=None,
        state_dir=tmp_path / "state",
        db_path=tmp_path / "state" / "openfactory.db",
        github_token=None,
        repo_default=None,
    )
    settings.ensure_dirs()
    return settings


async def _store(settings: Settings) -> Store:
    store = Store(settings.db_path)
    await store.init()
    return store


async def test_factory_boots_disconnected(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    readiness = await setup.factory_readiness(settings, await _store(settings))
    assert readiness.ready is False
    assert set(readiness.missing) == {"ai_account", "repository"}
    assert readiness.account_connected is False
    assert readiness.repo_connected is False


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
    store = await _store(settings)
    await store.set_login("opencode", "login")

    async def validate(repo: str, token: str, api_url: str) -> tuple[str, str]:  # noqa: ARG001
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
    active = await setup.effective_settings(settings, store)
    assert active.repo_default == "acme/widgets"
    assert active.repo_default_branch == "main"
    assert active.github_token == "ghp-token"
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_GITHUB_TOKEN=ghp-token" in env
    stored = await store.get_factory_settings()
    assert stored[setup.KEY_REPO_DEFAULT] == "acme/widgets"

    readiness = await setup.disconnect_repository(settings, store)
    assert readiness.repo_connected is False
    assert readiness.ready is False
    active = await setup.effective_settings(settings, store)
    assert active.repo_default is None
    assert active.github_token is None
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_GITHUB_TOKEN=\n" in env


async def test_the_fixture_connector_needs_no_repo_name(tmp_path: Path) -> None:
    """The test factory's repository brings its own template source.

    ``OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture`` is the
    documented test-factory boot; the fixture provider copies
    ``settings.fixture_repo`` and ignores the repo name, so demanding one
    would leave the worker waiting for an activation that can never happen
    and every dispatched run stuck in ``queued``.
    """
    settings = Settings(_env_file=None, state_dir=tmp_path, testing=True, repo_connector="fixture")
    settings.ensure_dirs()
    store = await _store(settings)
    await store.set_login("opencode", "login")
    readiness = await setup.factory_readiness(settings, store)

    assert readiness.repo_connected is True
    assert readiness.ready is True
    assert readiness.missing == []


async def test_effective_settings_adopts_an_existing_manifest_install(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.repo_default = "acme/widgets"
    settings.github_token = "ghp-token"
    store = await _store(settings)
    await store.set_login("opencode", "login")

    await setup.seed_factory_settings(settings, store)
    first = await setup.effective_settings(settings, store)
    assert (await setup.factory_readiness(first, store)).ready is True

    # A second boot reads the database as the authority, without mutating the input.
    settings.repo_default = None
    second = await setup.effective_settings(settings, store)
    assert second.repo_default == "acme/widgets"
    assert (await setup.factory_readiness(second, store)).ready is True
    assert settings.repo_default is None


async def test_effective_settings_restores_a_previous_disconnect(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)
    await store.set_factory_settings(
        {setup.KEY_REPO_DEFAULT: ""}
    )

    settings.repo_default = "acme/widgets"
    effective = await setup.effective_settings(settings, store)

    assert effective.repo_default is None
    assert settings.repo_default == "acme/widgets"


def test_an_upgrade_removes_the_provider_keys_it_no_longer_uses(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "# generated\nOPENCODE_API_KEY=sk-old\nOPENFACTORY_OPENAI_API_KEY=sk-other\n"
        "OPENFACTORY_MODEL_CONNECTOR=opencode-go\nOPENFACTORY_ZEN_TESTER_MODEL=x\n"
        "OPENFACTORY_AGENT_RUNTIME=opencode\nOPENFACTORY_GITHUB_TOKEN=ghp-token\n"
        "OPENFACTORY_AGENT_IMAGE=mine\n",
        encoding="utf-8",
    )
    setup.remove_obsolete_env(env)
    assert env.read_text(encoding="utf-8") == (
        "# generated\nOPENFACTORY_GITHUB_TOKEN=ghp-token\nOPENFACTORY_AGENT_IMAGE=mine\n"
    )
    setup.remove_obsolete_env(tmp_path / "missing")  # a new install has none
