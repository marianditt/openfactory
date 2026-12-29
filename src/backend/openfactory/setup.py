"""Cockpit-driven factory setup.

The factory boots *disconnected*: no repository and no AI account. Setup is
repeatable — the operator can connect, change, or disconnect either side at any
time from the cockpit. Non-secret choices live in SQLite so a restart cannot
silently revert them; secrets are written only to the generated
``.openfactory/.env`` file (mounted at ``/state`` in Compose) and are never
returned by the API.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx

from .config import Settings
from .connectors.github import GitHubError, parse_repo_ref
from .models import (
    FactoryReadiness,
    SetupRepositoryUpdate,
)
from .store import Store

# Stable database keys. The cockpit and the startup hydrator share them.
KEY_REPO_CONNECTOR = "repo_connector"
KEY_REPO_DEFAULT = "repo_default"
KEY_REPO_BRANCH = "repo_default_branch"
KEY_PR_REVIEW = "pr_review"

# Entries of the generated `.env` that no longer mean anything. They held or
# described provider keys, so an upgrade deletes them instead of leaving
# secrets behind that nothing uses.
_OBSOLETE_ENV = re.compile(
    r"^(OPENCODE_API_KEY|OPENFACTORY_(MODEL_CONNECTOR|AGENT_RUNTIME|(ZEN|OPENAI)_\w+"
    r"|(IMPLEMENTER|PLANNER|ORCHESTRATOR|TESTER|REVIEWER)_MODEL|SANDBOX_VIRTUAL_KEYS))\s*="
)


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


async def factory_readiness(settings: Settings, store: Store) -> FactoryReadiness:
    # The test factory's fake agents work without an account.
    account_ok = settings.testing or bool(await store.get_logins())
    repo_ok = _repo_connected(settings)
    missing = [
        name for name, ok in (("ai_account", account_ok), ("repository", repo_ok)) if not ok
    ]
    return FactoryReadiness(
        ready=not missing,
        missing=missing,
        account_connected=account_ok,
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
            KEY_REPO_CONNECTOR: settings.repo_connector,
            KEY_REPO_DEFAULT: settings.repo_default or "",
            KEY_REPO_BRANCH: settings.repo_default_branch or "",
            KEY_PR_REVIEW: "1" if settings.pr_review else "0",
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
                "repo_connector": stored.get(KEY_REPO_CONNECTOR, settings.repo_connector),
                "repo_default": stored.get(KEY_REPO_DEFAULT) or None,
                "repo_default_branch": stored.get(KEY_REPO_BRANCH) or None,
                "pr_review": stored.get(KEY_PR_REVIEW, "1" if settings.pr_review else "0") == "1",
            }
        )
    return settings.model_copy(update=updates)


def _upsert_lines(lines: list[str], values: dict[str, str]) -> list[str]:
    """`lines` with each of `values` replacing its entry, or appended."""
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
    return output


def _update_env(path: Path, values: dict[str, str]) -> None:
    """Upsert values in the generated .env without disturbing other entries."""
    for key, value in values.items():
        if "\n" in value or "\r" in value:
            raise SetupError(f"{key} must not contain line breaks.")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    output = _upsert_lines(lines, values)
    path.write_text("\n".join(output) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def remove_obsolete_env(path: Path) -> None:
    """Delete the entries earlier versions used, provider keys above all."""
    if not path.is_file():
        return
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    kept = [line for line in lines if not _OBSOLETE_ENV.match(line.strip())]
    if kept != lines:
        path.write_text("".join(kept), encoding="utf-8")


async def _fetch_repository(base: str, token: str, full_name: str) -> httpx.Response:
    """Check the token, then ask GitHub for the repository."""
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "openfactory",
        "Authorization": f"Bearer {token}",
    }
    try:
        async with httpx.AsyncClient(timeout=20.0, headers=headers) as client:
            who = await client.get(f"{base}/user")
            if who.status_code in {401, 403}:
                raise SetupError("GitHub rejected the token (401/403)")
            if who.status_code >= 400:
                raise SetupError(f"GitHub /user returned {who.status_code}")
            return await client.get(f"{base}/repos/{full_name}")
    except httpx.HTTPError as exc:
        raise SetupError(f"could not reach {base}: {exc}") from exc


async def _validate_github(repo: str, token: str, api_url: str) -> tuple[str, str]:
    """Return ``(normalized_repo, message)`` or raise SetupError."""
    try:
        ref = parse_repo_ref(repo)
    except GitHubError as exc:
        raise SetupError(str(exc)) from exc

    repository = await _fetch_repository(api_url.rstrip("/"), token, ref.full_name)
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
        # The validation detail is intentionally not persisted.
        repo, _message = await _validate_github(
            payload.repo.strip(), token, settings.github_api_url
        )
    else:
        repo = payload.repo.strip()
    branch = (payload.branch or "").strip()
    secret = token if payload.connector == "github" else None
    await _save_repository(settings, store, repo, branch, secret)
    return await factory_readiness(await effective_settings(settings, store), store)


async def _save_repository(
    settings: Settings, store: Store, repo: str, branch: str, token: str | None
) -> None:
    """Record the connected repository; `token` is written to `.env` only."""
    pr_review = "1" if settings.pr_review else "0"
    await store.set_factory_settings(
        {
            KEY_REPO_CONNECTOR: settings.repo_connector,
            KEY_REPO_DEFAULT: repo,
            KEY_REPO_BRANCH: branch,
            KEY_PR_REVIEW: pr_review,
        }
    )
    env_values = {
        "OPENFACTORY_REPO_CONNECTOR": settings.repo_connector,
        "OPENFACTORY_REPO_DEFAULT": repo,
        "OPENFACTORY_REPO_DEFAULT_BRANCH": branch,
        "OPENFACTORY_PR_REVIEW": pr_review,
    }
    if token:
        env_values["OPENFACTORY_GITHUB_TOKEN"] = token
    _update_env(settings.env_file_path, env_values)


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
    return await factory_readiness(await effective_settings(settings, store), store)
