"""The Compose stack contract: what the committed compose.yaml must guarantee
for the agents' network boundary to hold.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from openfactory.egress import PORT

REPO_ROOT = Path(__file__).resolve().parents[3]


def the_compose_stack() -> dict:
    """Given the committed stack definition, as Compose would read it."""
    return yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))


def test_agents_reach_the_internet_through_the_backend_only() -> None:
    backend = the_compose_stack()["services"]["backend"]
    assert "agent" in backend["networks"]
    assert backend["environment"]["OPENFACTORY_AGENT_PROXY_URL"] == f"http://backend:{PORT}"


def test_the_networks_stay_split_by_egress() -> None:
    # given the committed stack
    stack = the_compose_stack()
    services = stack["services"]
    networks = stack["networks"]

    # then the agent network is internal (no egress — the backend's host
    # filter is its only other member); the checks network has egress for dependency
    # pulls and docker-in-docker, and no OpenFactory service joins it.
    assert networks["agent"]["internal"] is True
    assert "internal" not in networks["checks"]
    assert set(services) == {"backend", "cockpit"}
    assert "agent" not in services["cockpit"].get("networks", [])


def test_the_stack_never_clobbers_env_file_secrets() -> None:
    # given the committed stack
    stack = the_compose_stack()

    # then no service re-declares a secret in its environment block:
    # `environment:` overrides env_file; re-declaring a secret here would
    # resolve ${VAR:-} from the compose process and replace the real key
    # with an empty string when the shell does not export it.
    for service in ("backend", "cockpit"):
        env = stack["services"][service].get("environment", {})
        assert "OPENFACTORY_GITHUB_TOKEN" not in env, service

    # and the backend loads its secrets from the generated env file
    assert "env_file" in stack["services"]["backend"]
