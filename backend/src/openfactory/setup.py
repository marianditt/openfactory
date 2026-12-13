"""Cockpit-driven factory setup.

The factory boots *disconnected*: no repository and no agent runtime. Setup is
repeatable — the operator can connect, change, or disconnect either side at any
time from the cockpit. Non-secret choices live in SQLite so a restart cannot
silently revert them; secrets are written only to the generated
``.openfactory/.env`` file (mounted at ``/state`` in Compose) and are never
returned by the API.
"""

from __future__ import annotations

from pathlib import Path

import httpx

from .config import Settings
from .connectors.github import GitHubError, parse_repo_ref
from .connectors.models import preflight_model
from .gateway import apply_runtime_credentials
from .models import (
    FactoryReadiness,
    ModelPreflight,
    SetupRepositoryUpdate,
    SetupRuntimeUpdate,
)
from .runtimes import (
    get_runtime,
    runtime_connected,
    runtime_secret_name,
)
from .store import Store

# Stable database keys. The cockpit and the startup hydrator share them.
KEY_AGENT_RUNTIME = "agent_runtime"
KEY_REPO_CONNECTOR = "repo_connector"
KEY_REPO_DEFAULT = "repo_default"
KEY_REPO_BRANCH = "repo_default_branch"
KEY_PR_REVIEW = "pr_review"


class SetupError(ValueError):
    """A cockpit setup change that cannot be applied as requested."""


def _repo_connected(settings: Settings) -> bool:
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


def _seed(settings: Settings) -> dict[str, str]:
    """Adopt an existing manifest/env configuration on first boot."""
    return {
        KEY_AGENT_RUNTIME: settings.agent_runtime,
        KEY_REPO_CONNECTOR: settings.repo_connector,
        KEY_REPO_DEFAULT: settings.repo_default or "",
        KEY_REPO_BRANCH: settings.repo_default_branch or "",
        KEY_PR_REVIEW: "1" if settings.pr_review else "0",
    }


async def hydrate_factory_settings(settings: Settings, store: Store) -> None:
    """Make the database the authority for non-secret setup choices.

    On a factory that predates cockpit setup the database has no rows yet; seed
    it from the manifest/env so existing installs are auto-adopted instead of
    being forced through setup again.
    """
    stored = await store.get_factory_settings()
    if not stored:
        await store.set_factory_settings(_seed(settings))
        return
    settings.agent_runtime = stored.get(KEY_AGENT_RUNTIME, settings.agent_runtime)
    settings.repo_connector = stored.get(KEY_REPO_CONNECTOR, settings.repo_connector)
    settings.repo_default = stored.get(KEY_REPO_DEFAULT) or None
    settings.repo_default_branch = stored.get(KEY_REPO_BRANCH) or None
    settings.pr_review = stored.get(KEY_PR_REVIEW, "1" if settings.pr_review else "0") == "1"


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
    """Prove the runtime credential can serve the connector's preset model."""
    secret = runtime_secret_name(settings)
    field = "openai_api_key" if secret == "OPENFACTORY_OPENAI_API_KEY" else "opencode_api_key"
    probe = settings.model_copy(update={field: key})
    return await preflight_model(probe, probe.coder_model_id)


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
    if secret == "OPENCODE_API_KEY":
        settings.opencode_api_key = key
    else:
        settings.openai_api_key = key
    settings.agent_runtime = provider.name
    await store.set_factory_settings({KEY_AGENT_RUNTIME: provider.name})
    await apply_runtime_credentials(settings)
    return factory_readiness(settings)


async def disconnect_runtime(settings: Settings, store: Store) -> FactoryReadiness:
    secret = runtime_secret_name(settings)
    _update_env(settings.env_file_path, {secret: ""})
    if secret == "OPENCODE_API_KEY":
        settings.opencode_api_key = None
    else:
        settings.openai_api_key = None
    await store.set_factory_settings({KEY_AGENT_RUNTIME: settings.agent_runtime})
    await apply_runtime_credentials(settings)
    return factory_readiness(settings)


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
        repo, message = await _validate_github(
            payload.repo.strip(), token, settings.github_api_url
        )
    else:
        repo = payload.repo.strip()
        message = ""
    branch = (payload.branch or "").strip() or None

    settings.repo_default = repo
    settings.repo_default_branch = branch
    if payload.connector == "github" and token:
        settings.github_token = token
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
    return factory_readiness(settings)


async def disconnect_repository(settings: Settings, store: Store) -> FactoryReadiness:
    settings.repo_default = None
    settings.repo_default_branch = None
    settings.github_token = None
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
    return factory_readiness(settings)
