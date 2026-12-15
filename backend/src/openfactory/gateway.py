"""Apply runtime credential changes to the running model gateway.

LiteLLM resolves ``os.environ/...`` credentials from its process environment at
startup, so a plain container restart would keep the old key. Recreating only
the gateway service is the targeted apply step: no full-stack restart, and the
backend, cockpit, database, and run state stay up.

The backend runs inside the Compose stack, so it reaches the host project
through Compose's same-path mount and the host Docker socket. Installs that run
without Compose (local development, tests) simply skip this step; the next
``openfactory up`` applies the credential.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
from pathlib import Path

import httpx

from .config import Settings

logger = logging.getLogger(__name__)

GATEWAY_SERVICE = "litellm"
_TIMEOUT_SECONDS = 90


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


def gateway_recreate_command() -> list[str] | None:
    """The Compose command that recreates only the gateway, or ``None``.

    ``None`` means this install cannot apply credentials itself: the values
    are still persisted in ``.env`` and take effect on the next ``up``.
    """
    project = os.environ.get("OPENFACTORY_PROJECT_DIR")
    compose_file = os.environ.get("OPENFACTORY_COMPOSE_FILE")
    env_file = os.environ.get("OPENFACTORY_ENV_FILE")
    if not project or not compose_file or not env_file:
        return None
    if not Path(compose_file).is_file():
        logger.warning("gateway apply skipped: %s is not available", compose_file)
        return None
    compose = compose_command()
    if compose is None:
        logger.warning("gateway apply skipped: Docker Compose is not installed")
        return None
    return [
        *compose,
        "-f",
        compose_file,
        "--project-directory",
        project,
        "--env-file",
        env_file,
        "up",
        "-d",
        "--no-deps",
        "--force-recreate",
        GATEWAY_SERVICE,
    ]


async def apply_runtime_credentials(settings: Settings) -> bool:
    """Recreate the gateway so it reads the credential written to ``.env``."""
    command = gateway_recreate_command()
    if command is None:
        return False
    env = dict(os.environ)
    # The stack files interpolate the host project path through the invoking
    # process: `${PWD}` in the dev Compose file, `${OPENFACTORY_STATE_DIR}` in
    # the release one. Inside the backend container neither points at the host
    # project, so pin both to the mounted path Compose must see.
    env["PWD"] = env["OPENFACTORY_PROJECT_DIR"]
    env["OPENFACTORY_STATE_DIR"] = env["OPENFACTORY_PROJECT_DIR"]
    logger.info("applying runtime credentials: recreating the %s gateway", GATEWAY_SERVICE)
    process = await asyncio.create_subprocess_exec(
        *command,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=_TIMEOUT_SECONDS)
    except TimeoutError:
        process.kill()
        await process.wait()
        logger.warning("gateway apply timed out after %ss", _TIMEOUT_SECONDS)
        return False
    if process.returncode != 0:
        detail = (output or b"").decode("utf-8", "replace").strip()
        logger.warning(
            "gateway apply failed (exit %s): %s",
            process.returncode,
            detail[-2000:] or "no output",
        )
        return False
    await _wait_for_gateway(settings)
    return True


async def _wait_for_gateway(settings: Settings, timeout: float = 60.0) -> bool:
    """Wait until the recreated gateway answers, so the first run can use it."""
    url = f"{settings.litellm_base_url.rstrip('/')}/health/readiness"
    headers = {"Authorization": f"Bearer {settings.litellm_master_key}"}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                response = await client.get(url, headers=headers)
            if response.status_code == 200:
                logger.info("gateway is ready")
                return True
        except httpx.HTTPError:
            pass
        await asyncio.sleep(1.0)
    logger.warning("gateway did not become ready within %ss", timeout)
    return False
