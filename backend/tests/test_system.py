"""Tests for cockpit-driven system version reporting and stack upgrades."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import httpx
import pytest

from openfactory import __version__
from openfactory.config import Settings
from openfactory.system import (
    UpgradeError,
    _download_compose,
    _parse_version,
    _upgrade_helper_command,
    is_newer,
    start_upgrade,
    version_status,
)


def test_parse_version() -> None:
    assert _parse_version("v1.2.3") == (1, 2, 3)
    assert _parse_version("1.2.3") == (1, 2, 3)
    assert _parse_version("v0.1") == (0, 1, 0)
    assert _parse_version("dev") is None
    assert _parse_version(None) is None
    assert _parse_version("v1.2.3-rc1") is None


def test_is_newer() -> None:
    assert is_newer("v1.2.3", "v1.2.2")
    assert is_newer("v1.3.0", "v1.2.9")
    assert is_newer("v2.0.0", "v1.9.9")
    assert not is_newer("v1.2.3", "v1.2.3")
    assert not is_newer("v1.2.2", "v1.2.3")
    # A dev build never compares as upgradable.
    assert not is_newer("v1.2.3", "0.1.0-dev")
    assert not is_newer("nonsense", "v1.2.3")


@pytest.mark.asyncio
async def test_version_status_tolerates_a_failed_check(monkeypatch) -> None:
    async def unreachable(*args, **kwargs):
        return None

    monkeypatch.setattr("openfactory.system.latest_release", unreachable)
    status = await version_status(Settings())
    assert status.current == __version__
    assert status.latest is None
    assert status.update_available is False


@pytest.mark.asyncio
async def test_start_upgrade_requires_a_release_install(monkeypatch, tmp_path: Path) -> None:
    # Compose sets OPENFACTORY_SELF_IMAGE only in the release stack; a dev
    # checkout or local run must refuse with actionable guidance instead of
    # half-starting an upgrade.
    monkeypatch.delenv("OPENFACTORY_SELF_IMAGE", raising=False)
    settings = Settings(state_dir=tmp_path)
    with pytest.raises(UpgradeError, match="installed OpenFactory release"):
        await start_upgrade(settings)


@pytest.mark.asyncio
async def test_start_upgrade_rejects_when_not_newer(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENFACTORY_SELF_IMAGE", "ghcr.io/marianditt/openfactory-backend:v9.9.9")
    monkeypatch.setenv("OPENFACTORY_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("OPENFACTORY_COMPOSE_FILE", str(tmp_path / "compose.yaml"))
    monkeypatch.setenv("OPENFACTORY_ENV_FILE", str(tmp_path / ".env"))

    async def same_release(*args, **kwargs):
        return {"tag_name": __version__, "html_url": "https://example.com", "assets": []}

    monkeypatch.setattr("openfactory.system.latest_release", same_release)
    # The docker gate runs before the version comparison; stub the lookup so
    # the rejection under test never depends on the host having Docker.
    real_which = shutil.which

    def fake_which(name, *args, **kwargs):
        if name == "docker":
            return "/usr/bin/docker"
        return real_which(name, *args, **kwargs)

    monkeypatch.setattr("openfactory.system.shutil.which", fake_which)
    settings = Settings(state_dir=tmp_path)
    with pytest.raises(UpgradeError, match="not newer"):
        await start_upgrade(settings)


@pytest.mark.asyncio
async def test_download_rejects_an_incompatible_compose_file(monkeypatch) -> None:
    original = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(
            lambda request: httpx.Response(200, text="services:\n  openfactory-backend: {}\n")
        )
        return original(*args, **kwargs)

    monkeypatch.setattr("openfactory.system.httpx.AsyncClient", client_factory)
    with pytest.raises(UpgradeError, match="compatible"):
        await _download_compose("https://example.com/compose.yaml")


@pytest.mark.asyncio
async def test_download_accepts_a_proxy_only_compose_file(monkeypatch) -> None:
    """A stack without the retired LiteLLM sidecar must still upgrade."""
    original = httpx.AsyncClient
    modern = (
        "services:\n"
        "  openfactory-backend:\n"
        "    image: ghcr.io/marianditt/openfactory-backend:v9.9.9\n"
        "  openfactory-cockpit:\n"
        "    image: ghcr.io/marianditt/openfactory-cockpit:v9.9.9\n"
        "volumes:\n"
        "  - ${OPENFACTORY_STATE_DIR}:/state\n"
    )

    def client_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, text=modern))
        return original(*args, **kwargs)

    monkeypatch.setattr("openfactory.system.httpx.AsyncClient", client_factory)
    content = await _download_compose("https://example.com/compose.yaml")
    assert "openfactory-backend:" in content


def test_upgrade_helper_carries_the_host_paths(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENFACTORY_PROJECT_DIR", str(tmp_path))
    command = _upgrade_helper_command(
        "docker",
        "image:test",
        str(tmp_path),
        str(tmp_path / "compose.yaml"),
        str(tmp_path / ".env"),
        "compose up -d --wait",
    )
    flags = dict(
        command[i + 1].split("=", 1) for i in range(len(command) - 1) if command[i] == "-e"
    )
    assert flags["OPENFACTORY_STATE_DIR"] == str(tmp_path)
    assert flags["OPENFACTORY_PROJECT_DIR"] == str(tmp_path)
    assert flags["OPENFACTORY_COMPOSE_FILE"] == str(tmp_path / "compose.yaml")
    assert flags["OPENFACTORY_ENV_FILE"] == str(tmp_path / ".env")
    assert command[-1] == "compose up -d --wait"
    assert f"{tmp_path}:{tmp_path}" in command  # the state directory bind mount


def test_version_from_build_env(monkeypatch) -> None:
    monkeypatch.setenv("OPENFACTORY_VERSION", "v42.0.1")
    import importlib

    import openfactory

    importlib.reload(openfactory)
    try:
        assert openfactory.__version__ == "v42.0.1"
    finally:
        monkeypatch.delenv("OPENFACTORY_VERSION")
        importlib.reload(openfactory)
    assert os.environ.get("OPENFACTORY_VERSION") is None
