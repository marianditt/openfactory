"""Factory version reporting and cockpit-driven stack upgrades.

OpenFactory releases are unified: one semver tags the CLI binary, the backend,
cockpit, and sandbox images, and the release Compose file. The backend reports
its own version (baked into the image as ``OPENFACTORY_VERSION``), checks GitHub
for the latest release, and can roll the running stack to it: it downloads that
release's Compose file into the state directory and starts a detached helper
container — the backend image itself, which ships the Compose CLI — that pulls
the new images and recreates the stack. The helper is independent of the
backend container it replaces, so the swap completes even though the request
that started it dies with the old container.

The host CLI binary is upgraded separately by ``openfactory upgrade``; the
cockpit reports when it is behind.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import time
from pathlib import Path

import httpx

from . import __version__
from .config import Settings
from .manifest import COMPOSE_NAME, ENV_NAME
from .models import SystemUpgrade, SystemVersion

logger = logging.getLogger(__name__)

# Where releases are published; forks point this at their own repository.
RELEASE_REPO = os.environ.get("OPENFACTORY_RELEASE_REPO", "marianditt/openfactory")
GITHUB_API = os.environ.get("OPENFACTORY_GITHUB_API", "https://api.github.com")
ASSET_COMPOSE = "compose.yaml"

_CHECK_TTL_SECONDS = 600.0
_latest_cache: dict[str, object] = {"fetched_at": 0.0, "release": None}


def compose_command() -> list[str] | None:
    """The Compose invocation available to this install, or ``None``."""
    binary = shutil.which("docker-compose")
    if binary:
        return [binary]
    # Compose v2 is a Docker CLI plugin. Debian's backend image installs the
    # standalone binary, but a host-style image may only expose the plugin.
    if shutil.which("docker"):
        return ["docker", "compose"]
    return None


class UpgradeError(ValueError):
    """A stack upgrade that cannot be started as requested."""


def _parse_version(value: str | None) -> tuple[int, ...] | None:
    """Parse a version tag like ``v1.2.3`` into comparable integers."""
    if not value:
        return None
    parts = value.strip().lstrip("vV").split(".")
    if len(parts) > 3:
        return None
    parts = [*parts, "0", "0"][:3]
    try:
        return tuple(int(part) for part in parts)
    except ValueError:
        return None


def is_newer(candidate: str, current: str) -> bool:
    """True when ``candidate`` is a strictly newer release than ``current``."""
    left, right = _parse_version(candidate), _parse_version(current)
    if left is None or right is None:
        # Unparseable versions (a dev checkout, a fork scheme) never trigger.
        return False
    return left > right


async def _fetch_release(path: str) -> dict | None:
    url = f"{GITHUB_API.rstrip('/')}/repos/{RELEASE_REPO}{path}"
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "openfactory",
    }
    try:
        async with httpx.AsyncClient(timeout=15.0, headers=headers) as client:
            response = await client.get(url)
    except httpx.HTTPError as exc:
        logger.warning("release check failed for %s: %s", url, exc)
        return None
    if response.status_code >= 400:
        logger.warning("release check returned %s for %s", response.status_code, url)
        return None
    payload = response.json()
    return payload if isinstance(payload, dict) else None


async def latest_release(*, refresh: bool = False) -> dict | None:
    """The latest published release, cached briefly to keep polls cheap.

    ``None`` means the check failed (offline, rate limited): the cockpit then
    reports the running version without an update hint.
    """
    now = time.monotonic()
    if not refresh and now - float(_latest_cache["fetched_at"]) < _CHECK_TTL_SECONDS:
        return _latest_cache["release"]  # type: ignore[return-value]
    release = await _fetch_release("/releases/latest")
    _latest_cache["fetched_at"] = now
    _latest_cache["release"] = release
    return release


def _asset_url(release: dict, name: str) -> str | None:
    for asset in release.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == name:
            url = asset.get("browser_download_url")
            return str(url) if url else None
    return None


async def version_status(settings: Settings) -> SystemVersion:  # noqa: ARG001 - interface signature
    """The running version and the latest published one, best effort."""
    release = await latest_release()
    latest = str(release["tag_name"]) if release and release.get("tag_name") else None
    return SystemVersion(
        current=__version__,
        latest=latest,
        update_available=bool(latest) and is_newer(latest, __version__),
        release_url=str(release["html_url"]) if release and release.get("html_url") else None,
    )


def _stage_compose(path: Path, content: str) -> None:
    """Put a downloaded stack definition in place, backing up the old one.

    Writing through a temp file keeps a failed download from leaving a
    truncated Compose file behind. The files belong to the state directory's
    owner, not to this container's root: the CLI manages them too.
    """
    owner = path.parent.stat()
    temp = path.with_suffix(".yaml.new")
    temp.write_text(content, encoding="utf-8")
    os.chown(temp, owner.st_uid, owner.st_gid)
    if path.is_file():
        # A failed upgrade should be reversible from the state directory alone.
        backup = path.with_name(path.name + ".bak")
        shutil.copyfile(path, backup)
        os.chown(backup, owner.st_uid, owner.st_gid)
    temp.replace(path)


async def _download_compose(url: str) -> str:
    try:
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            response = await client.get(url)
    except httpx.HTTPError as exc:
        raise UpgradeError(f"could not download the release Compose file: {exc}") from exc
    if response.status_code >= 400:
        raise UpgradeError(
            f"the release Compose file returned {response.status_code}; try again in a moment"
        )
    content = response.text
    required = ("openfactory-backend:", "openfactory-cockpit:", "OPENFACTORY_STATE_DIR")
    if not all(token in content for token in required):
        raise UpgradeError(
            "the downloaded Compose file does not look like a compatible "
            "OpenFactory stack (missing the backend, cockpit, or state mount)"
        )
    return content


async def _compose_supports_wait(compose: list[str]) -> bool:
    """Whether this Compose CLI has ``up --wait`` (v2 and newer)."""
    try:
        process = await asyncio.create_subprocess_exec(
            *compose,
            "version",
            "--short",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        output, _ = await asyncio.wait_for(process.communicate(), timeout=10)
    except (OSError, TimeoutError):
        return False
    if process.returncode != 0:
        return False
    match = re.search(r"v?(\d+)\.", output.decode("utf-8", "replace"))
    return bool(match and int(match.group(1)) >= 2)


def _upgrade_helper_command(docker: str, image: str, state: str, helper: str) -> list[str]:
    """Build the detached Compose helper invocation.

    The release Compose file needs one value, the host path of the state
    directory; every other path in it is derived from that.
    """
    return [
        docker,
        "run",
        "-d",
        "--rm",
        "--label",
        "openfactory.managed=true",
        "-e",
        f"OPENFACTORY_STATE_DIR={state}",
        "-v",
        "/var/run/docker.sock:/var/run/docker.sock",
        "-v",
        f"{state}:{state}",
        image,
        "sh",
        "-c",
        helper,
    ]


async def start_upgrade(settings: Settings, *, force: bool = False) -> SystemUpgrade:
    """Roll the running stack to the latest release via a detached helper.

    The helper container runs the *current* backend image (guaranteed present
    — it is running) and only orchestrates Compose: pull the new images, then
    recreate the stack. Because it is detached, it survives the backend
    container being replaced underneath it.
    """
    docker, image, compose_file = _installation()
    target, asset = await _upgrade_target(force)

    # The new stack definition goes in place first; the helper pulls and
    # recreates against it. It is written through this container's own mount
    # of the state directory; at the host path the directory is read-only.
    content = await _download_compose(asset)
    try:
        _stage_compose(settings.state_dir / COMPOSE_NAME, content)
    except OSError as exc:
        raise UpgradeError(f"could not write the release Compose file: {exc}") from exc

    state = str(Path(compose_file).parent)
    helper = await _helper_script(compose_file, state)
    await _launch_helper(_upgrade_helper_command(docker, image, state, helper), target)
    return SystemUpgrade(status="upgrading", target=target)


def _installation() -> tuple[str, str, str]:
    """The docker binary, backend image, and Compose file of this install."""
    image = os.environ.get("OPENFACTORY_SELF_IMAGE")
    # The Compose file's place on the host, set by that file itself. The state
    # directory is where it lies: nothing else is trusted to know it.
    compose_file = os.environ.get("OPENFACTORY_COMPOSE_FILE")
    if not image or not compose_file:
        raise UpgradeError(
            "stack upgrades need an installed OpenFactory release. In a source "
            "checkout, rebuild with `openfactory up` (or make up) instead."
        )
    docker = shutil.which("docker")
    if docker is None:
        raise UpgradeError("docker was not found on PATH.")
    return docker, image, compose_file


async def _upgrade_target(force: bool) -> tuple[str, str]:
    """The release to move to and the URL of its Compose file."""
    release = await latest_release()
    if not release or not release.get("tag_name"):
        raise UpgradeError(
            f"could not determine the latest release from {RELEASE_REPO}; "
            "check your network and try again"
        )
    target = str(release["tag_name"])
    if not force and not is_newer(target, __version__):
        raise UpgradeError(f"{target} is not newer than the running {__version__}.")
    asset = _asset_url(release, ASSET_COMPOSE)
    if not asset:
        raise UpgradeError(f"release {target} has no {ASSET_COMPOSE} asset.")
    return target, asset


async def _helper_script(compose_file: str, state: str) -> str:
    """The shell line the helper container runs."""
    compose = compose_command() or ["docker", "compose"]
    env_file = str(Path(state) / ENV_NAME)
    base = shlex.join(
        [*compose, "-f", compose_file, "--project-directory", state, "--env-file", env_file]
    )
    # Without --wait the helper exits as soon as Compose starts the containers,
    # so the upgrade would count as done while the services are still starting.
    # Compose v2 can wait for health; v1 falls back to the old behaviour.
    wait = " --wait" if await _compose_supports_wait(compose) else ""
    return f"{base} pull && {base} up -d --remove-orphans{wait}"


async def _launch_helper(command: list[str], target: str) -> None:
    process = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    output, _ = await asyncio.wait_for(process.communicate(), timeout=60)
    if process.returncode != 0:
        detail = (output or b"").decode("utf-8", "replace").strip()
        raise UpgradeError(f"could not start the upgrade helper: {detail[-400:]}")
    container = (output or b"").decode("utf-8", "replace").strip()[:12]
    logger.info("stack upgrade to %s started (helper %s)", target, container)
