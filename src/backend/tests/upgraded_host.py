"""A host right after an upgrade from v1 to v2: what stays and what goes."""

from __future__ import annotations

import socket

from fake_docker_host import MANAGED, PROJECT_LABEL, FakeDockerHost

from openfactory.config import Settings
from openfactory.harnesses import HARNESSES
from openfactory.sandbox.docker import DockerSandbox, SandboxError

REGISTRY = "ghcr.io/acme"
PROJECT = "acme-factory"
OURS = {PROJECT_LABEL: PROJECT}
FOREIGN = {PROJECT_LABEL: "other"}
RUN = {**MANAGED, "openfactory.run": "run_1"}


def image(name: str, tag: str) -> str:
    return f"{REGISTRY}/openfactory-{name}:{tag}"


OLD_BACKEND_DIGEST = f"{REGISTRY}/openfactory-backend@sha256:{'0' * 64}"
OLD_CHECKS = ["sha256:os", "sha256:gate-v1"]
CHECKS = ["sha256:os", "sha256:gate-pinned"]

OUTDATED_IMAGES = {
    image("backend", "v1"),
    image("cockpit", "v1"),
    image("agent", "v1"),
    image("gate", "v1"),
    OLD_BACKEND_DIGEST,
    "openfactory-claude-code:superseded",
    "openfactory-tools:outdated",
    "openfactory-tools:stacked",
}
REMOVED = {
    "container": {"stopped-managed", f"{PROJECT}-retired-1"},
    "network": {f"{PROJECT}_retired", "orphan-managed-net"},
    "volume": {f"{PROJECT}_retired-data", "orphan-managed-vol", "acme-accounts-retired-harness"},
    "image": OUTDATED_IMAGES,
}


def release_settings(state_dir, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "state_dir": state_dir,
        "self_image": image("backend", "v2"),
        "testing": False,
        "account_volume": "acme-accounts",
        "agent_image": image("agent", "pinned"),
        "checks_image": image("gate", "pinned"),
        "checks_dind_image": image("gate", "dind-custom"),
        "agent_network": f"{PROJECT}_agent",
        "checks_network": f"{PROJECT}_checks",
    }
    return Settings(_env_file=None, **{**values, **overrides})


def _current_images(host: FakeDockerHost, settings: Settings) -> None:
    host.add_image(image("backend", "v2"), ["sha256:backend-v2"])
    host.add_image(image("cockpit", "v2"), ["sha256:cockpit-v2"])
    host.add_image(settings.agent_image, ["sha256:agent-pinned"])
    host.add_image(settings.checks_image, CHECKS)
    host.add_image(settings.checks_dind_image, ["sha256:dind"])
    for harness in HARNESSES.values():
        ref = harness.image(settings)
        if not host.find("image", ref):
            host.add_image(ref, [f"sha256:harness-{harness.name}"])
    host.add_image("openfactory-tools:same", CHECKS)
    host.add_image("openfactory-tools:current", [*CHECKS, "sha256:t1"], parent=settings.checks_image)


def _outdated_images(host: FakeDockerHost) -> None:
    for name in ("backend", "cockpit", "agent"):
        host.add_image(image(name, "v1"), [f"sha256:{name}-v1"])
    host.add_image(image("gate", "v1"), OLD_CHECKS)
    host.add_image(OLD_BACKEND_DIGEST, ["sha256:backend-v0"])
    host.add_image("openfactory-claude-code:superseded", ["sha256:claude-old"])
    outdated = [*OLD_CHECKS, "sha256:t2"]
    host.add_image("openfactory-tools:outdated", outdated, parent=image("gate", "v1"))
    host.add_image("openfactory-tools:stacked", [*CHECKS, "sha256:t3", "sha256:t4"])


def _bystander_images(host: FakeDockerHost) -> None:
    """Images that fail one of the two conditions: the label or the repository."""
    for ref in (
        image("sandbox", "v1"),
        image("backend-extra", "v1"),
        "ghcr.io/stranger/openfactory-backend:v1",
        "someone/openfactory-tools:1",
    ):
        host.add_image(ref, [f"sha256:{ref}"])
    host.add_image(image("agent", "unlabelled"), ["sha256:unlabelled"], labels={})
    host.add_image("postgres:16", ["sha256:postgres"], labels={})


def _containers(host: FakeDockerHost, settings: Settings) -> None:
    for service in ("backend", "cockpit"):
        labels = {**MANAGED, **OURS, "com.docker.compose.service": service}
        host.add_container(f"{PROJECT}-{service}-1", image(service, "v2"), labels, running=True)
    retired = {**OURS, "com.docker.compose.service": "retired"}
    host.add_container(f"{PROJECT}-retired-1", image("cockpit", "v1"), retired)
    host.add_container("stopped-managed", image("backend", "v1"), MANAGED)
    host.add_container("running-run", settings.checks_image, RUN, running=True)
    host.add_container("stopped-run", settings.checks_image, RUN)
    host.add_container("stopped-foreign", "postgres:16", FOREIGN)
    host.add_container("stopped-unlabelled", "postgres:16", {})


def _networks(host: FakeDockerHost, settings: Settings) -> None:
    for name in (f"{PROJECT}_default", settings.agent_network, settings.checks_network):
        host.add_network(name, OURS)
    host.add_network(f"{PROJECT}_retired", OURS)
    host.add_network("orphan-managed-net", MANAGED)
    host.add_network("busy-managed-net", MANAGED)
    host.add_network("bystander-net", {})
    host.add_network("other_default", FOREIGN)
    host.connect("running-run", "busy-managed-net")


def _volumes(host: FakeDockerHost, settings: Settings) -> None:
    for harness in HARNESSES:
        host.add_volume(f"{settings.account_volume}-{harness}", MANAGED)
    host.add_volume(f"{settings.account_volume}-retired-harness", MANAGED)
    host.add_volume(f"{PROJECT}_retired-data", OURS)
    host.add_volume("orphan-managed-vol", MANAGED)
    host.add_volume("busy-managed-vol", MANAGED)
    host.add_volume("bystander-vol", {})
    host.add_volume("other_data", FOREIGN)
    host.mount("stopped-run", "busy-managed-vol")


def seen_from_backend(host: FakeDockerHost, settings: Settings, monkeypatch) -> None:
    """Let the cleanup find its own container and the checks image on `host`."""
    own_id = host.find("container", f"{PROJECT}-backend-1")["Id"][:12]
    monkeypatch.setenv("HOSTNAME", own_id)
    monkeypatch.setattr(socket, "gethostname", lambda: own_id)

    async def checks_image_id(self) -> str:  # noqa: ARG001
        found = host.find("image", settings.checks_image)
        if found is None:
            raise SandboxError("the checks image cannot be restored")
        return found["Id"]

    monkeypatch.setattr(DockerSandbox, "checks_image_id", checks_image_id)


def mentions(entries, aliases: set[str]) -> bool:
    return any(alias in str(entry) for entry in entries for alias in aliases)


def upgraded_host(settings: Settings) -> FakeDockerHost:
    host = FakeDockerHost()
    _current_images(host, settings)
    _outdated_images(host)
    _bystander_images(host)
    _containers(host, settings)
    _networks(host, settings)
    _volumes(host, settings)
    return host
