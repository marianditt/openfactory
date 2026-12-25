"""Tests for cockpit-driven system version reporting and stack upgrades."""

from __future__ import annotations

import asyncio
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
    _writable_compose_path,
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
    async def unreachable(*args, **kwargs):  # noqa: ARG001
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
@pytest.mark.skipif(shutil.which("docker") is None, reason="the upgrade path requires the docker CLI")
async def test_start_upgrade_rejects_when_not_newer(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPENFACTORY_SELF_IMAGE", "ghcr.io/marianditt/openfactory-backend:v9.9.9")
    monkeypatch.setenv("OPENFACTORY_PROJECT_DIR", str(tmp_path))
    monkeypatch.setenv("OPENFACTORY_COMPOSE_FILE", str(tmp_path / "compose.yaml"))
    monkeypatch.setenv("OPENFACTORY_ENV_FILE", str(tmp_path / ".env"))

    async def same_release(*args, **kwargs):  # noqa: ARG001
        return {"tag_name": __version__, "html_url": "https://example.com", "assets": []}

    monkeypatch.setattr("openfactory.system.latest_release", same_release)
    # The docker availability gate runs before the version comparison; with
    # Docker present the test exercises the real path, and a host without
    # it skips honestly instead of faking the lookup.
    settings = Settings(state_dir=tmp_path)
    with pytest.raises(UpgradeError, match="not newer"):
        await start_upgrade(settings)


@pytest.mark.asyncio
async def test_download_rejects_an_incompatible_compose_file(monkeypatch) -> None:
    original = httpx.AsyncClient

    def client_factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(
            lambda request: httpx.Response(200, text="services:\n  openfactory-backend: {}\n")  # noqa: ARG005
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
        kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(200, text=modern))  # noqa: ARG005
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


def test_writable_compose_path_maps_the_host_view(tmp_path: Path) -> None:
    """The backend container sees the state directory twice: read-only at
    its host path (what the helper and the daemon address) and read-write
    at OPENFACTORY_STATE_DIR. A stack file inside it maps between the
    views; one outside is written where it stands."""
    host = tmp_path / "host-state"
    container = tmp_path / "state"
    settings = Settings(state_dir=container)
    mapped = _writable_compose_path(str(host / "compose.yaml"), str(host), settings)
    assert mapped == container / "compose.yaml"
    elsewhere = tmp_path / "elsewhere" / "compose.yaml"
    assert _writable_compose_path(str(elsewhere), str(host), settings) == elsewhere


def _release_env(monkeypatch: pytest.MonkeyPatch, host: Path) -> None:
    """The release stack's view of the backend container's environment."""
    monkeypatch.setenv("OPENFACTORY_SELF_IMAGE", "ghcr.io/marianditt/openfactory-backend:v9.9.9")
    monkeypatch.setenv("OPENFACTORY_PROJECT_DIR", str(host))
    monkeypatch.setenv("OPENFACTORY_COMPOSE_FILE", str(host / "compose.yaml"))
    monkeypatch.setenv("OPENFACTORY_ENV_FILE", str(host / ".env"))


def _fake_release(monkeypatch: pytest.MonkeyPatch) -> None:
    """A latest release with a Compose asset, downloadable without network."""

    async def newer(*args, **kwargs):  # noqa: ARG001
        return {
            "tag_name": "v9.9.10",
            "html_url": "https://example.com/release",
            "assets": [
                {"name": "compose.yaml", "browser_download_url": "https://example.com/compose.yaml"}
            ],
        }

    async def download(url: str) -> str:  # noqa: ARG001
        return "services:\n  openfactory-backend: {image: v9.9.10}\n"

    async def no_wait(compose: list[str]) -> bool:  # noqa: ARG001
        return False

    monkeypatch.setattr("openfactory.system.latest_release", newer)
    monkeypatch.setattr("openfactory.system._download_compose", download)
    monkeypatch.setattr("openfactory.system._compose_supports_wait", no_wait)
    monkeypatch.setattr(
        "openfactory.system.shutil.which",
        lambda name: "/usr/bin/docker" if name == "docker" else None,
    )


@pytest.mark.asyncio
async def test_start_upgrade_stages_the_stack_through_the_writable_mount(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cockpit upgrade must not write through the host-path view.

    The release stack mounts the state directory read-only at its host
    path inside the backend container, so writing the downloaded Compose
    file there failed with EROFS — the cockpit saw an internal server
    error and nothing upgraded. The file is staged through the read-write
    mount instead (the same directory), and the helper still orchestrates
    Compose against the host paths the daemon resolves.
    """
    host = tmp_path / "host-state"
    container = tmp_path / "state"
    host.mkdir()
    container.mkdir()
    (host / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    previous = "services:\n  openfactory-backend: {image: v9.9.9}\n"
    (container / "compose.yaml").write_text(previous, encoding="utf-8")

    _release_env(monkeypatch, host)
    _fake_release(monkeypatch)

    launched: list[list[str]] = []

    class _Started:
        returncode = 0

        async def communicate(self):
            return b"abcdef123456", b""

    async def fake_exec(*argv: str, **kwargs: object) -> _Started:  # noqa: ARG001
        launched.append(list(argv))
        return _Started()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    settings = Settings(state_dir=container)
    result = await start_upgrade(settings, force=True)

    assert result.status == "upgrading"
    assert result.target == "v9.9.10"
    # Staged through the read-write view of the state directory...
    staged = (container / "compose.yaml").read_text(encoding="utf-8")
    assert "openfactory-backend: {image: v9.9.10}" in staged
    # ...with the previous definition kept for a reversible rollback.
    assert (container / "compose.yaml.bak").read_text(encoding="utf-8") == previous
    # The helper is still launched against the host paths.
    helper = launched[0]
    assert helper[0] == "/usr/bin/docker"
    assert f"OPENFACTORY_COMPOSE_FILE={host / 'compose.yaml'}" in helper
    assert f"OPENFACTORY_PROJECT_DIR={host}" in helper
    # `${PWD}` in the release Compose file must resolve to the host state
    # dir so the recreated stack can drive another cockpit upgrade.
    assert f"PWD={host}" in helper
    assert f"{host}:{host}" in helper  # the state directory bind mount


@pytest.mark.asyncio
async def test_start_upgrade_reports_a_failed_stage_as_guidance(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Whatever keeps the Compose file from being written must reach the
    cockpit as an UpgradeError (a 409 with guidance), never a 500."""
    host = tmp_path / "host-state"
    host.mkdir()
    blocked = tmp_path / "blocked"  # occupies the state dir's own path
    blocked.write_text("occupied", encoding="utf-8")

    _release_env(monkeypatch, host)
    _fake_release(monkeypatch)

    settings = Settings(state_dir=blocked)
    with pytest.raises(UpgradeError, match="could not write the release Compose file"):
        await start_upgrade(settings, force=True)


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
