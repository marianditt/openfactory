"""Removal of the artifacts an upgrade leaves behind.

The new backend runs this after it starts, so it covers upgrades from the CLI
and from the cockpit alike. It only ever removes what carries the factory's
labels, never forces a removal, and keeps whatever a container still refers to.
What is removed and what is kept is described in ``docs/upgrading.md``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from .accounts import storage
from .config import Settings
from .harnesses import HARNESSES
from .manifest import COMPOSE_NAME
from .sandbox import DockerSandbox
from .sandbox.docker import MANAGED_LABEL, RUN_LABEL

logger = logging.getLogger(__name__)

Docker = Callable[[tuple[str, ...]], Awaitable[tuple[int, str, str]]]

_PROJECT_LABEL = "com.docker.compose.project"
_SERVICE_LABEL = "com.docker.compose.service"
_ONEOFF_LABEL = "com.docker.compose.oneoff"
_NETWORK_LABEL = "com.docker.compose.network"
_MANAGED_FILTER = f"label={MANAGED_LABEL}=true"
# The services of the release's Compose file.
_STACK_SERVICES = frozenset({"backend", "cockpit"})
_RELEASE_IMAGES = ("backend", "cockpit", "agent", "gate")
_TOOLS_REPOSITORY = "openfactory-tools"
_LOCAL_REPOSITORIES = ("openfactory-claude-code", _TOOLS_REPOSITORY)
# A removal that may succeed a little later, while Compose replaces services.
_BUSY = ("is in use", "has active endpoints", "is being used by", "already in progress")


@dataclass
class CleanupReport:
    removed: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


async def run_docker(argv: tuple[str, ...]) -> tuple[int, str, str]:
    """Run the docker binary with ``argv``: exit code, stdout, and stderr."""
    try:
        process = await asyncio.create_subprocess_exec(
            shutil.which("docker") or "docker",
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return 127, "", str(exc)
    try:
        stdout, stderr = await process.communicate()
    except asyncio.CancelledError:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    return process.returncode or 0, stdout.decode(errors="replace"), stderr.decode(errors="replace")


def is_current_project_tool(image_layers, checks_layers) -> bool:
    """Whether a project-tool image is built on the configured checks image.

    ``derive_image`` commits one container, which adds at most one layer.
    """
    image, checks = list(image_layers), list(checks_layers)
    return image[: len(checks)] == checks and len(image) <= len(checks) + 1


def _labels(info: dict) -> dict[str, str]:
    """The labels of an inspected container or image, or of a network."""
    config = info.get("Config")
    holder = config if isinstance(config, dict) else info
    return holder.get("Labels") or {}


def _layers(info: dict) -> list[str]:
    return (info.get("RootFS") or {}).get("Layers") or []


def _repository(reference: str) -> str:
    """An image reference without its tag and digest."""
    name = reference.partition("@")[0]
    head, separator, tail = name.rpartition(":")
    # A colon before the last slash belongs to a registry's port.
    return head if separator and "/" not in tail else name


def _canonical(reference: str) -> str:
    """A reference as Docker lists it in ``RepoTags`` or ``RepoDigests``."""
    name, _, digest = reference.partition("@")
    if digest:
        return f"{_repository(name)}@{digest}"
    return reference if _repository(reference) != reference else f"{reference}:latest"


def _repositories(self_image: str) -> frozenset[str]:
    """The image repositories the factory owns."""
    namespace, slash, _ = _repository(self_image).rpartition("/")
    released = (f"{namespace}{slash}openfactory-{name}" for name in _RELEASE_IMAGES)
    return frozenset((*released, *_LOCAL_REPOSITORIES))


def _configured_images(settings: Settings) -> set[str]:
    """Every image reference this installation is set to use."""
    references = {
        settings.self_image,
        settings.self_image.replace("-backend:", "-cockpit:"),
        settings.agent_image,
        settings.checks_image,
        settings.quality_image,
        settings.checks_dind_image,
        *(harness.image(settings) for harness in HARNESSES.values()),
    }
    references.discard(None)
    return references | {_canonical(reference) for reference in references}


def _is_kept(info: dict, keep: set[str]) -> bool:
    identity = info["Id"]
    names = {identity, *(info.get("RepoTags") or []), *(info.get("RepoDigests") or [])}
    digits = identity.removeprefix("sha256:")
    return bool(names & keep) or any(len(ref) >= 12 and digits.startswith(ref) for ref in keep)


def _owned_references(info: dict, repositories: frozenset[str]) -> list[str]:
    """The names to remove an image by; none when it is not the factory's."""
    if _labels(info).get(MANAGED_LABEL) != "true":
        return []
    tags, digests = (
        [ref for ref in info.get(key) or [] if _repository(ref) in repositories]
        for key in ("RepoTags", "RepoDigests")
    )
    # Removing a repository's last tag drops its digests too.
    return tags or digests


def _removal_order(
    found: list[tuple[dict, list[str]]], checks: tuple[str, list[str]] | None
) -> list[str]:
    """Outdated project-tool images first, then the other images.

    Without the checks image, every project-tool image is kept.
    """
    tools: list[str] = []
    others: list[str] = []
    for info, references in found:
        if all(_repository(ref) != _TOOLS_REPOSITORY for ref in references):
            others += references
        elif checks is not None and not is_current_project_tool(_layers(info), checks[1]):
            tools += references
    return tools + others


def _in_current_stack(labels: dict[str, str], project: str | None) -> bool:
    return (
        project is not None
        and labels.get(_PROJECT_LABEL) == project
        and labels.get(_SERVICE_LABEL) in _STACK_SERVICES
        and labels.get(_ONEOFF_LABEL) != "True"
    )


def _is_default_network(info: dict, project: str | None) -> bool:
    if project is None:
        return False
    labels = _labels(info)
    return info.get("Name") == f"{project}_default" or (
        labels.get(_PROJECT_LABEL) == project and labels.get(_NETWORK_LABEL) == "default"
    )


def _used_networks(containers: list[dict]) -> set[str]:
    """Names and ids of the networks any container refers to, stopped ones too."""
    used: set[str] = set()
    for container in containers:
        networks = (container.get("NetworkSettings") or {}).get("Networks") or {}
        used.update(networks)
        used.update((entry or {}).get("NetworkID") or "" for entry in networks.values())
    used.discard("")
    return used


def _used_volumes(containers: list[dict]) -> set[str]:
    return {
        mount.get("Name")
        for container in containers
        for mount in container.get("Mounts") or []
        if mount.get("Type") == "volume"
    }


class _Cleanup:
    """One cleanup pass and its report."""

    def __init__(
        self, settings: Settings, docker: Docker, attempts: int, retry_delay: float
    ) -> None:
        self.settings = settings
        self.docker = docker
        self.attempts = attempts
        self.retry_delay = retry_delay
        self.project: str | None = None
        self.report = CleanupReport()

    # ── reading ─────────────────────────────────────────────────────────────

    async def _list(self, *argv: str) -> list[str] | None:
        """The ids or names a listing prints, or None when it failed."""
        code, stdout, stderr = await self.docker(argv)
        if code != 0:
            self.report.failed.append(f"docker {' '.join(argv)}: {stderr.strip()}")
            return None
        return list(dict.fromkeys(stdout.split()))

    async def _inspect(self, reference: str) -> dict | None:
        """One object's description; None when it is gone or unreadable."""
        code, stdout, stderr = await self.docker(("inspect", reference))
        if code == 0:
            found = json.loads(stdout)
            return found[0] if found else None
        if "no such" not in stderr.lower():
            self.report.failed.append(f"inspect {reference}: {stderr.strip()}")
        return None

    async def _inspect_all(self, references: list[str]) -> list[dict]:
        found = [await self._inspect(reference) for reference in references]
        return [info for info in found if info is not None]

    async def _labelled(self, *listing: str) -> list[str]:
        """What the listing shows with the managed or the project label."""
        filters = [_MANAGED_FILTER]
        if self.project is not None:
            filters.append(f"label={_PROJECT_LABEL}={self.project}")
        found: dict[str, None] = {}
        for label in filters:
            found.update(dict.fromkeys(await self._list(*listing, "--filter", label) or []))
        return list(found)

    async def _containers(self) -> list[dict] | None:
        """Every container there is; None when Docker cannot list them."""
        ids = await self._list("ps", "-a", "-q")
        return None if ids is None else await self._inspect_all(ids)

    # ── waiting for the upgrade helper ──────────────────────────────────────

    async def _helper_running(self) -> bool | None:
        ids = await self._list(
            "ps", "-a", "-q", "--filter", _MANAGED_FILTER, "--filter", "status=running"
        )
        if ids is None:
            return None
        return any(
            _PROJECT_LABEL not in _labels(info) and RUN_LABEL not in _labels(info)
            for info in await self._inspect_all(ids)
        )

    async def helper_gone(self, timeout: float) -> bool:
        """Wait for the upgrade helper to exit; False when it may still run."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            running = await self._helper_running()
            if not running:
                return running is False
            remaining = deadline - loop.time()
            if remaining <= 0:
                logger.warning("the upgrade helper is still running; cleanup left to next boot")
                return False
            await asyncio.sleep(min(max(self.retry_delay, 0.01), remaining))

    # ── removing ────────────────────────────────────────────────────────────

    async def _remove(self, kind: str, reference: str, name: str) -> None:
        for attempt in range(1, self.attempts + 1):
            code, _, stderr = await self.docker((kind, "rm", reference))
            if code == 0:
                self.report.removed.append(name)
                return
            message = stderr.lower()
            if f"no such {kind}" in message:
                # Gone already, like a container that removes itself.
                return
            if attempt == self.attempts or not any(busy in message for busy in _BUSY):
                break
            await asyncio.sleep(self.retry_delay)
        self.report.failed.append(f"{kind} {name}: {stderr.strip()}")

    async def _remove_containers(self) -> None:
        ids = await self._labelled("ps", "-a", "-q", "--filter", "status=exited")
        for info in await self._inspect_all(ids):
            labels = _labels(info)
            if RUN_LABEL in labels or _in_current_stack(labels, self.project):
                continue
            name = str(info.get("Name") or info["Id"]).lstrip("/")
            await self._remove("container", info["Id"], name)

    async def _remove_networks(self) -> None:
        containers = await self._containers()
        if containers is None:
            return
        keep = _used_networks(containers)
        keep |= {self.settings.agent_network, self.settings.checks_network}
        for info in await self._inspect_all(await self._labelled("network", "ls", "-q")):
            name, identity = info["Name"], info["Id"]
            if info.get("Containers") or {name, identity} & keep:
                continue
            if not _is_default_network(info, self.project):
                await self._remove("network", identity, name)

    async def _remove_volumes(self) -> None:
        containers = await self._containers()
        if containers is None:
            return
        keep = _used_volumes(containers)
        keep |= {storage(self.settings, harness) for harness in HARNESSES.values()}
        for name in await self._labelled("volume", "ls", "-q"):
            if name not in keep:
                await self._remove("volume", name, name)

    async def _checks_image(self) -> tuple[str, list[str]] | None:
        """The checks image's id and layers, or None when it cannot be had."""
        try:
            identity = await DockerSandbox(self.settings).checks_image_id()
        except Exception:
            logger.warning("no checks image; keeping all project-tool images", exc_info=True)
            return None
        info = await self._inspect(identity)
        return None if info is None else (identity, _layers(info))

    async def _unused_images(self, keep: set[str]) -> list[dict]:
        """The managed images that are neither configured nor in use."""
        ids = await self._list("image", "ls", "-q", "--filter", _MANAGED_FILTER)
        return [info for info in await self._inspect_all(ids or []) if not _is_kept(info, keep)]

    async def _remove_images(self) -> None:
        containers = await self._containers()
        if containers is None:
            return
        checks = await self._checks_image()
        keep = _configured_images(self.settings)
        keep.update(filter(None, (container.get("Image") for container in containers)))
        if checks is not None:
            keep.add(checks[0])
        repositories = _repositories(self.settings.self_image)
        found = [
            (info, _owned_references(info, repositories))
            for info in await self._unused_images(keep)
        ]
        # Outdated project-tool images go before the images they are built on.
        for reference in _removal_order(found, checks):
            await self._remove("image", reference, reference)

    async def _remove_files(self) -> None:
        backup = self.settings.state_dir / f"{COMPOSE_NAME}.bak"
        try:
            backup.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.report.failed.append(f"{backup}: {exc}")
            return
        self.report.removed.append(str(backup))

    # ── the pass ────────────────────────────────────────────────────────────

    async def _attempt(self, step: Callable[[], Awaitable[None]]) -> None:
        """Run one step; its failure never stops the others."""
        try:
            await step()
        except Exception as exc:
            logger.warning("upgrade cleanup step failed", exc_info=True)
            self.report.failed.append(f"{step.__name__.strip('_')}: {exc}")

    async def _remove_docker_objects(self) -> None:
        # Without its own container the backend cannot tell the current stack.
        own = os.environ.get("HOSTNAME") or socket.gethostname()
        info = await self._inspect(own)
        if info is None:
            self.report.failed.append(f"the backend's own container {own} was not found")
            return
        self.project = _labels(info).get(_PROJECT_LABEL)
        for step in (
            self._remove_containers,
            self._remove_networks,
            self._remove_volumes,
            self._remove_images,
        ):
            await self._attempt(step)

    async def remove_all(self) -> None:
        await self._attempt(self._remove_docker_objects)
        await self._attempt(self._remove_files)


async def clean_after_upgrade(
    settings: Settings,
    docker: Docker,
    *,
    helper_timeout: float,
    attempts: int,
    retry_delay: float,
) -> CleanupReport:
    """Remove what the running version does not use; never raises.

    ``attempts`` is the total number of tries for each removal refused as in
    use. Only a release install outside testing mode removes anything.
    """
    cleanup = _Cleanup(settings, docker, attempts, retry_delay)
    if not settings.self_image or settings.testing:
        return cleanup.report
    try:
        if await cleanup.helper_gone(helper_timeout):
            await cleanup.remove_all()
    except Exception as exc:
        logger.warning("upgrade cleanup failed", exc_info=True)
        cleanup.report.failed.append(f"upgrade cleanup: {exc}")
    return cleanup.report
