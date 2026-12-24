from __future__ import annotations

from pathlib import Path

import pytest

from openfactory import setup
from openfactory.config import Settings
from openfactory.manifest import Manifest, ProjectConfig, load_manifest, save_manifest
from openfactory.models import (
    ModelPreflight,
    SetupConnectorUpdate,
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

    async def ok(settings_: Settings, **kwargs: object) -> ModelPreflight:  # noqa: ARG001
        return ModelPreflight(model=settings_.model_connector, ok=True, reason="ok", message="ok")

    monkeypatch.setattr(setup, "validate_model_key", ok)

    readiness = await setup.connect_runtime(
        settings, store, SetupRuntimeUpdate(provider="opencode", api_key="sk-live")
    )

    assert readiness.runtime_connected is True
    assert "repository" in readiness.missing
    assert readiness.ready is False
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENCODE_API_KEY=sk-live" in env
    # The secret is write-only: no readiness/config model carries it back.
    assert "sk-live" not in readiness.model_dump_json()
    stored = await store.get_factory_settings()
    assert stored[setup.KEY_AGENT_RUNTIME] == "opencode"
    assert all("sk-live" not in value for value in stored.values())


async def test_connect_runtime_rejects_an_invalid_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)

    async def reject(settings_: Settings, **kwargs: object) -> ModelPreflight:  # noqa: ARG001
        return ModelPreflight(
            model=settings_.model_connector,
            ok=False,
            reason="unauthorized",
            message="OpenCode rejected the key",
        )

    monkeypatch.setattr(setup, "validate_model_key", reject)

    with pytest.raises(setup.SetupError, match="rejected the key"):
        await setup.connect_runtime(
            settings, store, SetupRuntimeUpdate(provider="opencode", api_key="bad")
        )

    assert settings.opencode_api_key is None
    assert not (tmp_path / "state" / ".env").exists()


async def test_connect_runtime_never_depends_on_model_billability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Go key connects even while the preset model is not billable.

    The credential check lists models instead of completing a chat, so an
    entitlement failure on the preset model cannot block activation.
    """
    settings = _settings(tmp_path)
    store = await _store(settings)

    async def valid_key_but_empty_balance(settings_: Settings, **kwargs: object) -> ModelPreflight:  # noqa: ARG001
        return ModelPreflight(model=settings_.model_connector, ok=True, reason="ok", message="ok")

    monkeypatch.setattr(setup, "validate_model_key", valid_key_but_empty_balance)

    readiness = await setup.connect_runtime(
        settings, store, SetupRuntimeUpdate(provider="opencode", api_key="oc_sk-go")
    )

    assert readiness.runtime_connected is True


async def test_connect_runtime_rejects_an_unavailable_provider(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)

    with pytest.raises(setup.SetupError):
        await setup.connect_runtime(
            settings,
            store,
            SetupRuntimeUpdate(provider="unknown-runtime", api_key="sk-live"),
        )


@pytest.mark.usefixtures("monkeypatch")
async def test_switch_model_connector_applies_the_go_preset(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)
    manifest_path = tmp_path / "state" / "openfactory.yaml"
    save_manifest(Manifest(project=ProjectConfig(name="test")), manifest_path)

    readiness = await setup.switch_model_connector(
        settings, store, SetupConnectorUpdate(connector="opencode-go")
    )
    active = await setup.effective_settings(settings, store)

    assert active.model_connector == "opencode-go"
    assert active.zen_base_url == "https://opencode.ai/inference/go/openai/v1"
    assert active.zen_implementer_model == "glm-5.3"
    # The cheap-class agents follow the preset's planner default, and the
    # judgment-class ones its implementer default, so their aliases resolve upstream.
    assert active.zen_planner_model == "glm-5.3"
    assert active.zen_orchestrator_model == "glm-5.3"
    assert active.zen_tester_model == "glm-5.3"
    assert active.zen_reviewer_model == "glm-5.3"
    # Cockpit switching never mutates the caller's snapshot.
    assert settings.model_connector == "opencode-zen"
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_MODEL_CONNECTOR=opencode-go" in env
    assert "OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/inference/go/openai/v1" in env
    assert "OPENFACTORY_ZEN_IMPLEMENTER_MODEL=glm-5.3" in env
    assert "OPENFACTORY_ZEN_PLANNER_MODEL=glm-5.3" in env
    assert "OPENFACTORY_ZEN_ORCHESTRATOR_MODEL=glm-5.3" in env
    assert "OPENFACTORY_ZEN_TESTER_MODEL=glm-5.3" in env
    assert "OPENFACTORY_ZEN_REVIEWER_MODEL=glm-5.3" in env
    # The manifest follows, so the next `openfactory up` renders the same
    # preset instead of reverting the cockpit choice.
    manifest = load_manifest(manifest_path)
    assert manifest.models.connector == "opencode-go"
    assert manifest.models.zen_base_url == active.zen_base_url
    assert manifest.models.zen_implementer_model == "glm-5.3"
    assert manifest.models.zen_planner_model == "glm-5.3"
    assert manifest.models.zen_orchestrator_model == "glm-5.3"
    assert manifest.models.zen_tester_model == "glm-5.3"
    assert manifest.models.zen_reviewer_model == "glm-5.3"
    # No sidecar gateway config exists anymore: the proxy resolves the preset
    # from the live settings, so nothing else is written to disk.
    assert not (tmp_path / "state" / "docker").exists()
    stored = await store.get_factory_settings()
    assert stored[setup.KEY_MODEL_CONNECTOR] == "opencode-go"
    assert stored[setup.KEY_MODEL_BASE_URL] == active.zen_base_url
    assert stored[setup.KEY_MODEL_IMPLEMENTER] == "glm-5.3"
    assert stored[setup.KEY_MODEL_PLANNER] == "glm-5.3"
    assert stored[setup.KEY_MODEL_ORCHESTRATOR] == "glm-5.3"
    assert stored[setup.KEY_MODEL_TESTER] == "glm-5.3"
    assert stored[setup.KEY_MODEL_REVIEWER] == "glm-5.3"
    # Every agent follows the new preset so its alias resolves upstream.
    assert await store.get_agent_model("implementer") == "glm-5.3"
    assert await store.get_agent_model("planner") == "glm-5.3"
    assert await store.get_agent_model("orchestrator") == "glm-5.3"
    assert await store.get_agent_model("tester") == "glm-5.3"
    assert await store.get_agent_model("reviewer") == "glm-5.3"
    assert readiness.ready is False  # the runtime credential is still missing


@pytest.mark.usefixtures("monkeypatch")
async def test_switch_model_connector_keeps_custom_endpoint_values(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.openai_base_url = "https://llm.internal:8000/v1"
    settings.openai_implementer_model = "custom-model"
    store = await _store(settings)

    await setup.switch_model_connector(
        settings, store, SetupConnectorUpdate(connector="openai-compatible")
    )
    active = await setup.effective_settings(settings, store)

    assert active.model_connector == "openai-compatible"
    assert active.openai_base_url == "https://llm.internal:8000/v1"
    assert active.openai_implementer_model == "custom-model"
    env = (tmp_path / "state" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_MODEL_CONNECTOR=openai-compatible" in env
    assert "OPENFACTORY_ZEN_IMPLEMENTER_MODEL=" not in env
    # No preset model means every agent keeps its current model.
    assert await store.get_agent_model("implementer") is None
    assert await store.get_agent_model("orchestrator") is None
    assert await store.get_agent_model("tester") is None
    assert await store.get_agent_model("reviewer") is None


async def test_switch_model_connector_rejects_an_unknown_connector(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)

    with pytest.raises(setup.SetupError, match="unknown model connector"):
        await setup.switch_model_connector(settings, store, SetupConnectorUpdate(connector="nope"))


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


async def test_the_fixture_connector_needs_no_repo_name() -> None:
    """The test factory's repository brings its own template source.

    ``OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture`` is the
    documented test-factory boot; the fixture provider copies
    ``settings.fixture_repo`` and ignores the repo name, so demanding one
    would leave the worker waiting for an activation that can never happen
    and every dispatched run stuck in ``queued``.
    """
    settings = Settings(_env_file=None, testing=True, repo_connector="fixture")
    readiness = setup.factory_readiness(settings)

    assert readiness.repo_connected is True
    assert readiness.ready is True
    assert readiness.missing == []


async def test_effective_settings_adopts_an_existing_manifest_install(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.opencode_api_key = "sk-live"
    settings.repo_default = "acme/widgets"
    settings.github_token = "ghp-token"
    store = await _store(settings)

    await setup.seed_factory_settings(settings, store)
    first = await setup.effective_settings(settings, store)
    assert setup.factory_readiness(first).ready is True

    # A second boot reads the database as the authority, without mutating the input.
    settings.repo_default = None
    second = await setup.effective_settings(settings, store)
    assert second.repo_default == "acme/widgets"
    assert setup.factory_readiness(second).ready is True
    assert settings.repo_default is None


async def test_effective_settings_restores_a_previous_disconnect(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = await _store(settings)
    await store.set_factory_settings(
        {setup.KEY_REPO_DEFAULT: "", setup.KEY_AGENT_RUNTIME: "opencode"}
    )

    settings.repo_default = "acme/widgets"
    effective = await setup.effective_settings(settings, store)

    assert effective.repo_default is None
    assert settings.repo_default == "acme/widgets"


async def test_effective_settings_restores_a_switched_model_preset(tmp_path: Path) -> None:
    """A cockpit connector switch survives a restart of the backend."""
    settings = _settings(tmp_path)
    store = await _store(settings)
    await store.set_factory_settings(
        {
            setup.KEY_MODEL_CONNECTOR: "opencode-go",
            setup.KEY_MODEL_BASE_URL: "https://opencode.ai/inference/go/openai/v1",
            setup.KEY_MODEL_IMPLEMENTER: "glm-5.3",
            setup.KEY_MODEL_ORCHESTRATOR: "kimi-k3",
            setup.KEY_MODEL_TESTER: "glm-5.3-flash",
            setup.KEY_MODEL_REVIEWER: "glm-5.3",
        }
    )

    settings.model_connector = "opencode-zen"
    settings.zen_base_url = "https://opencode.ai/inference/openai/v1"
    settings.zen_implementer_model = "claude-opus-5"
    settings.zen_orchestrator_model = "claude-haiku-5-5"
    settings.zen_tester_model = "claude-opus-5"
    settings.zen_reviewer_model = "claude-opus-5"
    effective = await setup.effective_settings(settings, store)

    assert effective.model_connector == "opencode-go"
    assert effective.zen_base_url == "https://opencode.ai/inference/go/openai/v1"
    assert effective.zen_implementer_model == "glm-5.3"
    # The relay agents' own rows restore their own presets, independently.
    assert effective.zen_orchestrator_model == "kimi-k3"
    assert effective.zen_tester_model == "glm-5.3-flash"
    assert effective.zen_reviewer_model == "glm-5.3"
