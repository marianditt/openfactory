"""Cockpit-driven factory setup.

The factory boots *disconnected*: no repository and no agent runtime. Setup is
repeatable — the operator can connect, change, or disconnect either side at any
time from the cockpit. Non-secret choices live in SQLite so a restart cannot
silently revert them; secrets are written only to the generated
``.openfactory/.env`` file (mounted at ``/state`` in Compose) and are never
returned by the API.
"""

from __future__ import annotations

import logging
from pathlib import Path

import httpx

from .config import Settings
from .connectors.github import GitHubError, parse_repo_ref
from .connectors.models import get_model_connector, validate_model_key
from .manifest import load_manifest, save_manifest
from .models import (
    FactoryReadiness,
    ModelPreflight,
    SetupConnectorUpdate,
    SetupRepositoryUpdate,
    SetupRuntimeUpdate,
)
from .paths import MANIFEST_NAME
from .runtimes import (
    get_runtime,
    runtime_connected,
    runtime_secret_name,
)
from .store import Store

logger = logging.getLogger(__name__)

# Stable database keys. The cockpit and the startup hydrator share them.
KEY_AGENT_RUNTIME = "agent_runtime"
KEY_REPO_CONNECTOR = "repo_connector"
KEY_REPO_DEFAULT = "repo_default"
KEY_REPO_BRANCH = "repo_default_branch"
KEY_PR_REVIEW = "pr_review"
KEY_MODEL_CONNECTOR = "model_connector"
KEY_MODEL_BASE_URL = "zen_base_url"
KEY_MODEL_IMPLEMENTER = "zen_implementer_model"
KEY_MODEL_PLANNER = "zen_planner_model"
KEY_MODEL_ORCHESTRATOR = "zen_orchestrator_model"
KEY_MODEL_TESTER = "zen_tester_model"
KEY_MODEL_REVIEWER = "zen_reviewer_model"

# The generated `.env` variable names the cockpit writes for the model preset.
ENV_MODEL_CONNECTOR = "OPENFACTORY_MODEL_CONNECTOR"
ENV_ZEN_BASE_URL = "OPENFACTORY_ZEN_BASE_URL"
ENV_ZEN_IMPLEMENTER_MODEL = "OPENFACTORY_ZEN_IMPLEMENTER_MODEL"
ENV_ZEN_PLANNER_MODEL = "OPENFACTORY_ZEN_PLANNER_MODEL"
ENV_ZEN_ORCHESTRATOR_MODEL = "OPENFACTORY_ZEN_ORCHESTRATOR_MODEL"
ENV_ZEN_TESTER_MODEL = "OPENFACTORY_ZEN_TESTER_MODEL"
ENV_ZEN_REVIEWER_MODEL = "OPENFACTORY_ZEN_REVIEWER_MODEL"

# The judgment-class relay agents of the implement workflow: each rides its
# own alias behind the preset's implementer default and stays separately
# switchable. The mapping carries each agent's settings/database key and
# `.env` name.
JUDGMENT_CLASS_AGENTS = {
    "tester": (KEY_MODEL_TESTER, ENV_ZEN_TESTER_MODEL),
    "reviewer": (KEY_MODEL_REVIEWER, ENV_ZEN_REVIEWER_MODEL),
}

# The cheap-class agents (planning and routing/relaying): they follow the
# preset's planner default and stay separately switchable.
PLANNER_CLASS_AGENTS = {
    "planner": (KEY_MODEL_PLANNER, ENV_ZEN_PLANNER_MODEL),
    "orchestrator": (KEY_MODEL_ORCHESTRATOR, ENV_ZEN_ORCHESTRATOR_MODEL),
}


class SetupError(ValueError):
    """A cockpit setup change that cannot be applied as requested."""


def _repo_connected(settings: Settings) -> bool:
    # The test factory's fixture provider ships its own template source and
    # ignores the repo name, so the documented test-mode boot
    # (``OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture``)
    # activates without one. Production never selects this connector: the
    # provider registers only behind Settings(testing=True).
    if settings.testing and settings.repo_connector == "fixture":
        return True
    if not settings.repo_default:
        return False
    # GitHub additionally needs a credential to push and open pull requests.
    if settings.repo_connector == "github":
        return bool(settings.github_token)
    return True


def factory_readiness(settings: Settings) -> FactoryReadiness:
    runtime_ok = runtime_connected(settings)
    repo_ok = _repo_connected(settings)
    missing: list[str] = []
    if not runtime_ok:
        missing.append("agent_runtime")
    if not repo_ok:
        missing.append("repository")
    return FactoryReadiness(
        ready=not missing,
        missing=missing,
        agent_runtime=settings.agent_runtime,
        runtime_connected=runtime_ok,
        repo_connected=repo_ok,
    )


def _env_secrets(path: Path) -> dict[str, str | None]:
    """Read secret fields written by cockpit setup from the generated .env.

    Secrets are write-only: they live in `.env` (or the process environment
    already captured in `settings`), never in SQLite. Reading the file on each
    snapshot lets a cockpit secret change take effect without mutating the
    settings object any caller holds.
    """
    if not path.is_file():
        return {}
    pairs: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key, _, value = stripped.partition("=")
            pairs[key.strip()] = value.strip()
    updates: dict[str, str | None] = {}
    for field, env_name in (
        ("opencode_api_key", "OPENCODE_API_KEY"),
        ("openai_api_key", "OPENFACTORY_OPENAI_API_KEY"),
        ("github_token", "OPENFACTORY_GITHUB_TOKEN"),
    ):
        if env_name in pairs:
            updates[field] = pairs[env_name] or None
    return updates


async def seed_factory_settings(settings: Settings, store: Store) -> None:
    """Adopt an existing manifest/env configuration on first boot.

    Only called explicitly at startup when the database has no setup rows;
    afterwards SQLite is the authority for non-secret choices.
    """
    if await store.get_factory_settings():
        return
    await store.set_factory_settings(
        {
            KEY_AGENT_RUNTIME: settings.agent_runtime,
            KEY_REPO_CONNECTOR: settings.repo_connector,
            KEY_REPO_DEFAULT: settings.repo_default or "",
            KEY_REPO_BRANCH: settings.repo_default_branch or "",
            KEY_PR_REVIEW: "1" if settings.pr_review else "0",
            KEY_MODEL_CONNECTOR: settings.model_connector,
            KEY_MODEL_BASE_URL: settings.zen_base_url,
            KEY_MODEL_IMPLEMENTER: settings.zen_implementer_model,
            KEY_MODEL_PLANNER: settings.zen_planner_model,
            KEY_MODEL_ORCHESTRATOR: settings.zen_orchestrator_model,
            KEY_MODEL_TESTER: settings.zen_tester_model,
            KEY_MODEL_REVIEWER: settings.zen_reviewer_model,
        }
    )


async def effective_settings(settings: Settings, store: Store) -> Settings:
    """Build a fresh settings snapshot with the database as the authority.

    Non-secret setup choices live in SQLite; secrets and operational paths live
    in the environment/.env. Nothing is mutated in place: every call returns a
    new snapshot, so cockpit switches take effect without process-global state.
    """
    stored = await store.get_factory_settings()
    updates: dict[str, object] = _env_secrets(settings.env_file_path)
    if stored:
        updates.update(
            {
                "agent_runtime": stored.get(KEY_AGENT_RUNTIME, settings.agent_runtime),
                "repo_connector": stored.get(KEY_REPO_CONNECTOR, settings.repo_connector),
                "repo_default": stored.get(KEY_REPO_DEFAULT) or None,
                "repo_default_branch": stored.get(KEY_REPO_BRANCH) or None,
                "pr_review": stored.get(KEY_PR_REVIEW, "1" if settings.pr_review else "0") == "1",
                # Databases created before cockpit-switchable presets carry no
                # model rows; the manifest/env values stay in force for those.
                "model_connector": stored.get(KEY_MODEL_CONNECTOR, settings.model_connector),
            }
        )
        for key, field in (
            (KEY_MODEL_BASE_URL, "zen_base_url"),
            (KEY_MODEL_IMPLEMENTER, "zen_implementer_model"),
            *((model_key, model_key) for _name, (model_key, _env) in PLANNER_CLASS_AGENTS.items()),
            *((model_key, model_key) for _name, (model_key, _env) in JUDGMENT_CLASS_AGENTS.items()),
        ):
            if stored.get(key):
                updates[field] = stored[key]
    return settings.model_copy(update=updates)


def _update_env(path: Path, values: dict[str, str]) -> None:
    """Upsert values in the generated .env without disturbing other entries."""
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise SetupError(f"{key} must not contain line breaks.")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    remaining = dict(values)
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].strip()
            if key in remaining:
                output.append(f"{key}={remaining.pop(key)}")
                continue
        output.append(line)
    for key, value in remaining.items():
        output.append(f"{key}={value}")
    path.write_text("\n".join(output) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


async def _validate_runtime(settings: Settings, key: str) -> ModelPreflight:
    """Prove the runtime credential is accepted by the connector's endpoint.

    Listing models authenticates the key without spending balance or
    subscription usage, so connecting never depends on the preset model being
    billable — an OpenCode Go key connects fine even while the factory still
    points at the balance-billed Console preset. Whether a concrete model can
    serve a run is the model picker's per-model preflight, which reports the
    provider's own billing message.
    """
    secret = runtime_secret_name(settings)
    field = "openai_api_key" if secret == "OPENFACTORY_OPENAI_API_KEY" else "opencode_api_key"
    probe = settings.model_copy(update={field: key})
    return await validate_model_key(probe)


async def connect_runtime(
    settings: Settings, store: Store, payload: SetupRuntimeUpdate
) -> FactoryReadiness:
    try:
        provider = get_runtime(payload.provider)
    except ValueError as exc:
        raise SetupError(str(exc)) from exc
    if not provider.available:
        raise SetupError(f"{provider.label} is not available yet.")

    key = payload.api_key.strip()
    if not key:
        raise SetupError("An API key is required to connect the agent runtime.")

    check = await _validate_runtime(settings, key)
    if not check.ok:
        raise SetupError(check.message)

    secret = runtime_secret_name(settings)
    _update_env(settings.env_file_path, {secret: key})
    await store.set_factory_settings({KEY_AGENT_RUNTIME: provider.name})
    return factory_readiness(await effective_settings(settings, store))


async def disconnect_runtime(settings: Settings, store: Store) -> FactoryReadiness:
    secret = runtime_secret_name(settings)
    _update_env(settings.env_file_path, {secret: ""})
    await store.set_factory_settings({KEY_AGENT_RUNTIME: settings.agent_runtime})
    return factory_readiness(await effective_settings(settings, store))


def _update_manifest(settings: Settings) -> None:
    """Keep the manifest in sync so ``openfactory up`` re-renders the same preset.

    ``up`` renders the runtime environment from the manifest, so a cockpit
    switch that only touched the database and ``.env`` would be reverted by
    the next ``up``. A missing or unparsable manifest is skipped with a
    warning: the database and ``.env`` still authoritatively configure the
    running stack.
    """
    path = settings.state_dir / MANIFEST_NAME
    if not path.is_file():
        logger.warning("model preset switch: %s not found; up re-renders the old preset", path)
        return
    try:
        manifest = load_manifest(path)
    except ValueError as exc:
        logger.warning("model preset switch: could not update %s: %s", path, exc)
        return
    manifest.models.connector = settings.model_connector
    manifest.models.zen_base_url = settings.zen_base_url
    manifest.models.zen_implementer_model = settings.zen_implementer_model
    manifest.models.zen_planner_model = settings.zen_planner_model
    manifest.models.zen_orchestrator_model = settings.zen_orchestrator_model
    manifest.models.zen_tester_model = settings.zen_tester_model
    manifest.models.zen_reviewer_model = settings.zen_reviewer_model
    save_manifest(manifest, path)


async def switch_model_connector(
    settings: Settings, store: Store, payload: SetupConnectorUpdate
) -> FactoryReadiness:
    """Switch the model connector preset the backend's proxy forwards to.

    The preset is how, for example, an OpenCode Go subscriber points the
    factory away from the balance-billed Console default: selecting
    ``opencode-go`` applies the Go endpoint and the Go default implementer
    model.
    The choice is persisted in the database, the generated ``.env``, and the
    manifest, and takes effect immediately — the gateway proxy resolves the
    upstream from the live settings, so no service restart is needed.
    Custom endpoints (``openai-compatible``) keep the base URL and model the
    operator set.
    """
    try:
        connector = get_model_connector(payload.connector)
    except ValueError as exc:
        raise SetupError(str(exc)) from exc

    env_values = {ENV_MODEL_CONNECTOR: connector.name}
    db_values = {KEY_MODEL_CONNECTOR: connector.name}
    if connector.default_base_url:
        env_values[ENV_ZEN_BASE_URL] = connector.default_base_url
        db_values[KEY_MODEL_BASE_URL] = connector.default_base_url
    if connector.default_implementer_model:
        env_values[ENV_ZEN_IMPLEMENTER_MODEL] = connector.default_implementer_model
        db_values[KEY_MODEL_IMPLEMENTER] = connector.default_implementer_model
        # The implementer follows the new preset's default model. The model
        # picker can change it (and preflights the choice live).
        await store.set_agent_model("implementer", connector.default_implementer_model)
        # The relay agents are judgment-class work: they follow the preset's
        # implementer default so their aliases resolve on the new upstream,
        # and stay separately switchable per agent afterwards.
        for name, (model_key, env_name) in JUDGMENT_CLASS_AGENTS.items():
            env_values[env_name] = connector.default_implementer_model
            db_values[model_key] = connector.default_implementer_model
            await store.set_agent_model(name, connector.default_implementer_model)
    if connector.default_planner_model:
        for name, (model_key, env_name) in PLANNER_CLASS_AGENTS.items():
            env_values[env_name] = connector.default_planner_model
            db_values[model_key] = connector.default_planner_model
            # Both cheap-class agents follow the preset: their aliases must
            # resolve on the new upstream, or their runs would fail on the
            # first send.
            await store.set_agent_model(name, connector.default_planner_model)
    await store.set_factory_settings(db_values)
    _update_env(settings.env_file_path, env_values)
    updated = await effective_settings(settings, store)
    _update_manifest(updated)
    return factory_readiness(updated)


async def _validate_github(repo: str, token: str, api_url: str) -> tuple[str, str]:
    """Return ``(normalized_repo, message)`` or raise SetupError."""
    try:
        ref = parse_repo_ref(repo)
    except GitHubError as exc:
        raise SetupError(str(exc)) from exc

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "openfactory",
        "Authorization": f"Bearer {token}",
    }
    base = api_url.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=20.0, headers=headers) as client:
            who = await client.get(f"{base}/user")
            if who.status_code in {401, 403}:
                raise SetupError("GitHub rejected the token (401/403)")
            if who.status_code >= 400:
                raise SetupError(f"GitHub /user returned {who.status_code}")
            repository = await client.get(f"{base}/repos/{ref.full_name}")
    except httpx.HTTPError as exc:
        raise SetupError(f"could not reach {base}: {exc}") from exc

    if repository.status_code == 404:
        raise SetupError(f"{ref.full_name} was not found, or the token cannot see it")
    if repository.status_code >= 400:
        raise SetupError(f"GitHub returned {repository.status_code}")

    try:
        payload = repository.json()
    except ValueError:
        payload = {}
    permissions = payload.get("permissions") if isinstance(payload, dict) else {}
    if isinstance(permissions, dict) and permissions.get("push") is False:
        raise SetupError(
            f"the token can read {ref.full_name} but cannot push or open pull requests"
        )
    return ref.full_name, f"can push to {ref.full_name}"


async def connect_repository(
    settings: Settings, store: Store, payload: SetupRepositoryUpdate
) -> FactoryReadiness:
    if payload.connector != settings.repo_connector:
        raise SetupError(
            f"unknown repository connector {payload.connector!r} "
            f"(the active connector is {settings.repo_connector!r})"
        )

    token = (payload.token or "").strip() or settings.github_token
    if payload.connector == "github":
        if not token:
            raise SetupError("A GitHub token is required to connect a repository.")
        repo, message = await _validate_github(payload.repo.strip(), token, settings.github_api_url)
    else:
        repo = payload.repo.strip()
        message = ""
    branch = (payload.branch or "").strip() or None

    await store.set_factory_settings(
        {
            KEY_REPO_CONNECTOR: payload.connector,
            KEY_REPO_DEFAULT: repo,
            KEY_REPO_BRANCH: branch or "",
            KEY_PR_REVIEW: "1" if settings.pr_review else "0",
        }
    )
    env_values = {
        "OPENFACTORY_REPO_CONNECTOR": payload.connector,
        "OPENFACTORY_REPO_DEFAULT": repo,
        "OPENFACTORY_REPO_DEFAULT_BRANCH": branch or "",
        "OPENFACTORY_PR_REVIEW": "1" if settings.pr_review else "0",
    }
    if payload.connector == "github" and token:
        env_values["OPENFACTORY_GITHUB_TOKEN"] = token
    _update_env(settings.env_file_path, env_values)
    _ = message  # validation detail is intentionally not persisted
    return factory_readiness(await effective_settings(settings, store))


async def disconnect_repository(settings: Settings, store: Store) -> FactoryReadiness:
    await store.set_factory_settings(
        {
            KEY_REPO_CONNECTOR: settings.repo_connector,
            KEY_REPO_DEFAULT: "",
            KEY_REPO_BRANCH: "",
        }
    )
    _update_env(
        settings.env_file_path,
        {
            "OPENFACTORY_REPO_CONNECTOR": settings.repo_connector,
            "OPENFACTORY_REPO_DEFAULT": "",
            "OPENFACTORY_REPO_DEFAULT_BRANCH": "",
            "OPENFACTORY_GITHUB_TOKEN": "",
        },
    )
    return factory_readiness(await effective_settings(settings, store))
