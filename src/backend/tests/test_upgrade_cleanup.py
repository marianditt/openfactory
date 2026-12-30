"""The cleanup of unused OpenFactory artifacts after an upgrade."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fake_docker_host import KINDS, MANAGED
from upgraded_host import (
    OUTDATED_IMAGES,
    REMOVED,
    image,
    mentions,
    release_settings,
    seen_from_backend,
    upgraded_host,
)

from openfactory.upgrade_cleanup import clean_after_upgrade, is_current_project_tool

ATTEMPTS = 3


@pytest.fixture
def settings(tmp_path: Path):
    for name in ("compose.yaml.bak", "compose.yaml", ".env"):
        (tmp_path / name).write_text(name, encoding="utf-8")
    return release_settings(tmp_path)


@pytest.fixture
def host(settings, monkeypatch: pytest.MonkeyPatch):
    """The upgraded host, seen from inside its backend container."""
    fake = upgraded_host(settings)
    seen_from_backend(fake, settings, monkeypatch)
    yield fake
    assert fake.unknown == [], "docker calls the fake does not understand"


async def clean(settings, host, helper_timeout: float = 0.05):
    cleanup = clean_after_upgrade(
        settings, host, helper_timeout=helper_timeout, attempts=ATTEMPTS, retry_delay=0.01
    )
    return await asyncio.wait_for(cleanup, timeout=10)


def snapshot(host) -> dict[str, set[str]]:
    return {kind: host.names(kind) for kind in KINDS}


@pytest.mark.parametrize("kind", KINDS)
async def test_exactly_the_unused_artifacts_are_removed(settings, host, kind: str) -> None:
    before = host.names(kind)

    report = await clean(settings, host)

    assert before - host.names(kind) == REMOVED[kind]
    for name in REMOVED[kind]:
        assert mentions(report.removed, host.gone[name]), name
    assert list(report.failed) == []


async def test_only_the_compose_backup_is_deleted(settings, host) -> None:
    report = await clean(settings, host)

    assert sorted(path.name for path in settings.state_dir.iterdir()) == [".env", "compose.yaml"]
    assert mentions(report.removed, {"compose.yaml.bak"})


async def test_removals_go_by_kind_with_the_backup_last(settings, host) -> None:
    backup = settings.state_dir / "compose.yaml.bak"
    backup_present: list[bool] = []
    host.on_remove = lambda: backup_present.append(backup.exists())

    await clean(settings, host)

    order = [KINDS.index(kind) for kind, _ in host.attempts]
    assert order == sorted(order)
    assert set(order) == set(range(len(KINDS)))
    assert all(backup_present)
    assert not backup.exists()


async def test_no_removal_is_forced(settings, host) -> None:
    host.refusals["orphan-managed-vol"] = [99, "volume is in use"]

    await clean(settings, host)

    assert host.attempts
    assert not [call for call in host.calls if {"-f", "--force"} & set(call)]


async def test_outdated_tool_images_go_before_their_base(settings, host) -> None:
    await clean(settings, host)

    removals = [name for kind, name in host.attempts if kind == "image"]
    assert removals.index("openfactory-tools:outdated") < removals.index(image("gate", "v1"))


async def test_tool_images_stay_when_the_checks_image_is_unavailable(settings, host) -> None:
    host.objects["image"].remove(host.find("image", settings.checks_image))
    host.objects["container"] = [
        c for c in host.objects["container"] if c["Config"]["Image"] != settings.checks_image
    ]
    tools = {name for name in host.names("image") if name.startswith("openfactory-tools:")}

    await clean(settings, host)

    assert tools <= host.names("image")
    assert image("backend", "v1") not in host.names("image")


async def test_a_second_cleanup_finds_nothing(settings, host) -> None:
    await clean(settings, host)
    after_first = snapshot(host)

    report = await clean(settings, host)

    assert list(report.removed) == []
    assert list(report.failed) == []
    assert snapshot(host) == after_first


def assert_untouched(settings, host, before, report) -> None:
    assert host.attempts == []
    assert snapshot(host) == before
    assert (settings.state_dir / "compose.yaml.bak").exists()
    assert list(report.removed) == []


@pytest.mark.parametrize("override", [{"self_image": None}, {"testing": True}])
async def test_nothing_is_removed_outside_a_release(tmp_path, settings, host, override) -> None:
    before = snapshot(host)

    report = await clean(release_settings(tmp_path, **override), host)

    assert not [call for call in host.calls if {"rm", "rmi", "prune"} & set(call)]
    assert_untouched(settings, host, before, report)


async def test_a_running_helper_postpones_the_whole_cleanup(settings, host) -> None:
    host.add_container("helper", image("backend", "v1"), MANAGED, running=True)
    before = snapshot(host)

    report = await clean(settings, host)

    assert_untouched(settings, host, before, report)


async def test_the_cleanup_waits_for_the_helper_to_exit(settings, host) -> None:
    host.add_container("helper", image("backend", "v1"), MANAGED, running=True)
    helper = host.find("container", "helper")
    helper_alive: list[bool] = []
    host.on_remove = lambda: helper_alive.append(helper in host.objects["container"])
    # Like `docker run --rm`: the helper vanishes when it exits.
    asyncio.get_running_loop().call_later(0.1, host.objects["container"].remove, helper)

    await clean(settings, host, helper_timeout=5)

    assert helper_alive
    assert not any(helper_alive)
    assert not OUTDATED_IMAGES & host.names("image")


@pytest.mark.parametrize(
    ("name", "refusal"),
    [
        ("orphan-managed-net", "error while removing network: network has active endpoints"),
        ("orphan-managed-vol", "remove orphan-managed-vol: volume is in use"),
        (image("cockpit", "v1"), "conflict: image is being used by running container"),
    ],
)
async def test_a_removal_briefly_in_use_is_retried(settings, host, name, refusal) -> None:
    host.refusals[name] = [ATTEMPTS - 1, refusal]

    report = await clean(settings, host)

    assert name in host.gone
    assert mentions(report.removed, host.gone[name])
    assert list(report.failed) == []


async def test_a_removal_that_stays_in_use_is_reported(settings, host) -> None:
    name = "orphan-managed-vol"
    host.refusals[name] = [99, f"remove {name}: volume is in use"]

    report = await clean(settings, host)

    assert [attempt for _, attempt in host.attempts].count(name) == ATTEMPTS
    assert len(report.failed) == 1
    assert name in str(report.failed[0])
    assert "in use" in str(report.failed[0])
    assert not mentions(report.removed, {name})
    assert not OUTDATED_IMAGES & host.names("image")
    assert not (settings.state_dir / "compose.yaml.bak").exists()


async def test_a_failed_removal_does_not_stop_the_others(settings, host) -> None:
    name = "stopped-managed"
    host.refusals[name] = [99, "permission denied by the daemon"]

    report = await clean(settings, host)

    failures = [entry for entry in report.failed if name in str(entry)]
    assert len(failures) == 1
    assert "permission denied" in str(failures[0])
    assert REMOVED["network"].isdisjoint(host.names("network"))
    assert REMOVED["volume"].isdisjoint(host.names("volume"))
    assert image("agent", "v1") not in host.names("image")


BASE = ["sha256:a", "sha256:b"]


@pytest.mark.parametrize(
    ("layers", "current"),
    [
        (BASE, True),
        ([*BASE, "sha256:t"], True),
        ([*BASE, "sha256:t", "sha256:u"], False),
        (["sha256:x", "sha256:b", "sha256:t"], False),
        (["sha256:a", "sha256:x"], False),
        (["sha256:t", *BASE], False),
        (BASE[:1], False),
        ([], False),
    ],
)
def test_a_project_tool_is_current_on_the_checks_layers(layers, current: bool) -> None:
    assert is_current_project_tool(layers, BASE) is current
