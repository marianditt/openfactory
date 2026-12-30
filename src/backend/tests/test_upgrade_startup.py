"""The upgrade cleanup as the application's lifespan starts and stops it."""

from __future__ import annotations

import asyncio
import importlib
import shutil
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from conftest import REPO_ROOT
from fake_docker_host import MANAGED, FakeDockerHost
from upgraded_host import image, mentions, release_settings, seen_from_backend, upgraded_host

from openfactory import upgrade_cleanup
from openfactory.config import Settings
from openfactory.sandbox.docker import DockerSandbox
from openfactory.store import Store
from openfactory.worker import Worker

app_module = importlib.import_module("openfactory.api.app")

ENTRY = "backend.upgrade_cleanup"
IN_USE = "orphan-managed-vol"
BROKEN = "stopped-managed"
EXPORTED = (
    "self_image",
    "account_volume",
    "agent_image",
    "checks_image",
    "checks_dind_image",
    "agent_network",
    "checks_network",
)


class _Process:
    """A finished `docker` subprocess with the fake host's answer."""

    def __init__(self, code: int, out: str, err: str) -> None:
        self.returncode = code
        self._output = (out.encode(), err.encode())
        self.stdout, self.stderr = (_reader(data) for data in self._output)

    async def communicate(self, _input: bytes | None = None) -> tuple[bytes, bytes]:
        return self._output

    async def wait(self) -> int:
        return self.returncode

    def kill(self) -> None:
        pass


def _reader(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


class _EgressServer:
    """Stands in for the listening egress proxy."""

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass

    async def serve_forever(self) -> None:
        await asyncio.Event().wait()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc: object) -> None:
        pass


@dataclass
class Startup:
    """What the lifespan did: the worker, and the cleanup it launched."""

    host: FakeDockerHost
    worker_started: bool = False
    helper_timeout: float = 5
    cleanup_started: asyncio.Event = field(default_factory=asyncio.Event)
    cleanup_finished: bool = False
    cleanup_cancelled: bool = False
    cleanup_entry_recorded: asyncio.Event = field(default_factory=asyncio.Event)
    installer_calls: int = 0


def _stub_docker(monkeypatch: pytest.MonkeyPatch, host: FakeDockerHost) -> None:
    """Every `docker` subprocess is answered by the fake host."""
    real_exec, real_which = asyncio.create_subprocess_exec, shutil.which

    async def fake_exec(program, *argv, **kwargs):
        if Path(str(program)).name != "docker":
            return await real_exec(program, *argv, **kwargs)
        return _Process(*await host(tuple(str(arg) for arg in argv)))

    def which(name, *args, **kwargs):
        return "/usr/bin/docker" if name == "docker" else real_which(name, *args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(shutil, "which", which)
    monkeypatch.setattr(DockerSandbox, "_binary", lambda self: "/usr/bin/docker")  # noqa: ARG005


def _stub_installer(monkeypatch: pytest.MonkeyPatch, startup: Startup) -> None:
    """Stub the test-factory installer in the package that defines it."""

    def installer(*args, **kwargs):  # noqa: ARG001
        startup.installer_calls += 1

    monkeypatch.setattr("openfactory.testing.install_test_factory", installer)


def _stub_services(monkeypatch: pytest.MonkeyPatch, startup: Startup) -> None:
    """No proxy socket, no test-factory installation, no polling worker."""

    async def serve(*args, **kwargs):  # noqa: ARG001
        return _EgressServer()

    def load_plugins(*args, **kwargs):
        pass

    async def start(self) -> None:  # noqa: ARG001
        startup.worker_started = True

    async def stop(self) -> None:
        pass

    _stub_installer(monkeypatch, startup)
    monkeypatch.setattr(app_module, "load_plugins", load_plugins)
    monkeypatch.setattr("openfactory.egress.serve", serve)
    monkeypatch.setattr(Worker, "start", start)
    monkeypatch.setattr(Worker, "stop", stop)


def _spy_on_cleanup(monkeypatch: pytest.MonkeyPatch, startup: Startup) -> None:
    """The real cleanup, with short waits and its progress recorded."""
    real = upgrade_cleanup.clean_after_upgrade

    async def spy(*args, **kwargs):
        startup.cleanup_started.set()
        kwargs.update(helper_timeout=startup.helper_timeout, attempts=2, retry_delay=0.01)
        try:
            report = await real(*args, **kwargs)
        except asyncio.CancelledError:
            startup.cleanup_cancelled = True
            raise
        startup.cleanup_finished = True
        return report

    monkeypatch.setattr(app_module, "clean_after_upgrade", spy)


def _signal_cleanup_entry(monkeypatch: pytest.MonkeyPatch, startup: Startup) -> None:
    """Signal a waiter once the cleanup diagnostics entry is in the store."""
    real = Store.append_system_event

    async def append(self, *args, **kwargs):
        result = await real(self, *args, **kwargs)
        kind = args[0] if args else kwargs.get("kind")
        if kind == ENTRY:
            startup.cleanup_entry_recorded.set()
        return result

    monkeypatch.setattr(Store, "append_system_event", append)


def _release_environment(monkeypatch: pytest.MonkeyPatch, state_dir: Path) -> None:
    wanted = release_settings(state_dir)
    for name in EXPORTED:
        monkeypatch.setenv(f"OPENFACTORY_{name.upper()}", str(getattr(wanted, name)))
    monkeypatch.setenv("OPENFACTORY_STATE_DIR", str(state_dir))
    monkeypatch.setenv("OPENFACTORY_TESTING", "false")
    monkeypatch.setenv("OPENFACTORY_FIXTURE_REPO", str(REPO_ROOT / "fixtures" / "demo-repo"))
    for name in ("DB_PATH", "CHECKPOINTS_PATH", "GITHUB_TOKEN"):
        monkeypatch.delenv(f"OPENFACTORY_{name}", raising=False)


@pytest.fixture
def startup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Startup:
    """A release install right after an upgrade, with every host access faked."""
    _release_environment(monkeypatch, tmp_path)
    settings = Settings(_env_file=None)
    host = upgraded_host(settings)
    # Run containers belong to startup reconciliation, not to these tests.
    host.objects["container"] = [
        c for c in host.objects["container"] if "openfactory.run" not in c["Config"]["Labels"]
    ]
    seen_from_backend(host, settings, monkeypatch)
    state = Startup(host)
    _stub_docker(monkeypatch, host)
    _stub_services(monkeypatch, state)
    _spy_on_cleanup(monkeypatch, state)
    _signal_cleanup_entry(monkeypatch, state)
    return state


@asynccontextmanager
async def running_app():
    """Start the backend as it is served; neither end may hang."""
    app = app_module.create_app()
    lifespan = app.router.lifespan_context(app)
    await asyncio.wait_for(lifespan.__aenter__(), timeout=10)
    try:
        yield app
    finally:
        await asyncio.wait_for(lifespan.__aexit__(None, None, None), timeout=10)


async def events(kind: str) -> list:
    return await Store(Settings(_env_file=None).db_path).list_system_events(kind=kind)


async def recorded_cleanup(startup: Startup) -> list:
    await asyncio.wait_for(startup.cleanup_entry_recorded.wait(), timeout=10)
    return await events(ENTRY)


def refuse_two_removals(host: FakeDockerHost) -> None:
    host.refusals[IN_USE] = [99, f"remove {IN_USE}: volume is in use"]
    host.refusals[BROKEN] = [99, "permission denied by the daemon"]


def block_on_helper(startup: Startup) -> None:
    startup.helper_timeout = 60
    startup.host.add_container("helper", image("backend", "v1"), MANAGED, running=True)


async def assert_serving(startup: Startup) -> None:
    assert startup.worker_started
    assert len(await events("backend.ready")) == 1


async def test_a_release_start_records_one_cleanup_entry(startup: Startup) -> None:
    refuse_two_removals(startup.host)

    async with running_app():
        await recorded_cleanup(startup)
        await asyncio.sleep(0.1)
    entries = await events(ENTRY)

    assert len(entries) == 1
    removed, failed = entries[0].data["removed"], entries[0].data["failed"]
    assert mentions(removed, startup.host.gone["orphan-managed-net"])
    assert mentions(removed, startup.host.gone[image("agent", "v1")])
    assert not mentions(removed, {IN_USE, BROKEN})
    for name, reason in ((IN_USE, "in use"), (BROKEN, "permission denied")):
        assert any(name in str(entry) and reason in str(entry) for entry in failed), name


async def test_the_backend_serves_while_the_cleanup_waits(startup: Startup) -> None:
    block_on_helper(startup)

    async with running_app():
        await asyncio.wait_for(startup.cleanup_started.wait(), timeout=5)

        await assert_serving(startup)
        assert not startup.cleanup_finished
        assert startup.host.attempts == []
        assert await events(ENTRY) == []


async def test_the_backend_serves_when_removals_fail(startup: Startup) -> None:
    refuse_two_removals(startup.host)

    async with running_app():
        await recorded_cleanup(startup)

        await assert_serving(startup)


@pytest.mark.parametrize(
    ("variable", "value"), [("OPENFACTORY_SELF_IMAGE", None), ("OPENFACTORY_TESTING", "true")]
)
async def test_no_cleanup_starts_outside_a_release(
    startup: Startup, monkeypatch: pytest.MonkeyPatch, variable: str, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(variable)
    else:
        monkeypatch.setenv(variable, value)

    async with running_app():
        await asyncio.sleep(0.2)

    assert not startup.cleanup_started.is_set()
    assert not [call for call in startup.host.calls if {"rm", "rmi", "prune"} & set(call)]
    assert await events(ENTRY) == []
    if variable == "OPENFACTORY_TESTING":
        assert startup.installer_calls > 0


async def test_shutdown_cancels_a_pending_cleanup(startup: Startup) -> None:
    block_on_helper(startup)
    before = asyncio.all_tasks()

    async with running_app():
        await asyncio.wait_for(startup.cleanup_started.wait(), timeout=5)
    await asyncio.sleep(0)

    assert startup.cleanup_cancelled
    assert {task for task in asyncio.all_tasks() - before if not task.done()} == set()
    assert startup.host.attempts == []
