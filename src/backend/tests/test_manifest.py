"""The manifest: roundtrips through openfactory.yaml, upgrades from older
shapes, and where its defaults live.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openfactory import paths
from openfactory.manifest import AgentConfig, Manifest, load_manifest, save_manifest


def test_a_manifest_roundtrips_without_secrets(tmp_path: Path) -> None:
    # given a default manifest
    manifest = Manifest()

    # when it is written out and loaded back
    file = save_manifest(manifest, tmp_path / "openfactory.yaml")
    loaded = load_manifest(file)

    # then nothing changed
    assert loaded.project.name == "openfactory"
    assert loaded.apiVersion == "openfactory/v1"
    # The generated .env is owned by the CLI; the manifest records only the
    # non-secret choices and never carries credentials.
    raw = file.read_text(encoding="utf-8")
    assert "LITELLM_MASTER_KEY" not in raw
    assert "OPENCODE_API_KEY" not in raw


def test_the_plugin_path_defaults_under_the_state_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # given a machine with no plugin path override
    monkeypatch.delenv("OPENFACTORY_PLUGIN_PATH", raising=False)

    # then the manifest's plugins live under the project root's state
    # directory, wherever in the tree the process was started from
    assert Manifest().plugins.path == str(paths.PLUGINS_PATH)


def test_a_flat_sandbox_section_upgrades_to_the_split_profiles(tmp_path: Path) -> None:
    """A pre-split manifest's single image/network/timeout becomes the agent
    profile's; the checks profile gets its defaults."""
    # given a manifest written before the agent/checks split
    legacy = tmp_path / "openfactory.yaml"
    legacy.write_text(
        "\n".join(
            [
                "apiVersion: openfactory/v1",
                "project:",
                "  name: openfactory",
                "sandbox:",
                "  image: openfactory-sandbox:dev",
                "  network: openfactory-sandbox",
                "  timeout: 1800",
                "  uid: 1000",
                "  gid: 1000",
                "  virtual_keys: true",
                "checks:",
                "  auto: false",
            ]
        ),
        encoding="utf-8",
    )

    # when it is loaded
    manifest = load_manifest(legacy)

    # then the single profile became the agent's, and checks got defaults
    assert manifest.sandbox.agent.image == "openfactory-sandbox:dev"
    assert manifest.sandbox.agent.network == "openfactory-sandbox"
    assert manifest.sandbox.agent.timeout == 1800
    assert manifest.sandbox.checks.image == "openfactory-gate:dev"
    assert manifest.sandbox.checks.network == "openfactory-gate"
    assert manifest.sandbox.checks.timeout == 3600
    assert manifest.sandbox.uid == 1000

    # and a second save/load keeps the upgraded shape (idempotent migration)
    reloaded = load_manifest(save_manifest(manifest, tmp_path / "again.yaml"))
    assert reloaded.sandbox.agent.image == "openfactory-sandbox:dev"
    assert reloaded.sandbox.checks.network == "openfactory-gate"


def test_agent_entries_roundtrip_and_backfill_every_agent(tmp_path: Path) -> None:
    # given a default manifest: one entry per factory agent. Skills are
    # factory-owned built-ins now; the manifest carries no skill bodies and
    # no skills directory exists anywhere.
    every_agent = {
        "implementer",
        "planner",
        "plan_reviewer",
        "orchestrator",
        "tester",
        "implementation_reviewer",
    }
    manifest = Manifest()
    assert set(manifest.agents) == every_agent

    # when it roundtrips
    file = save_manifest(manifest, tmp_path / "openfactory.yaml")
    raw = file.read_text(encoding="utf-8")

    # then the agents are recorded without any skill body
    assert "agents:" in raw
    assert "skill:" not in raw
    assert set(load_manifest(file).agents) == every_agent

    # and a manifest written before an agent existed loads with its entry
    # backfilled, so the cockpit lists it
    legacy = save_manifest(
        Manifest(agents={"implementer": AgentConfig()}), tmp_path / "legacy.yaml"
    )
    assert set(load_manifest(legacy).agents) == every_agent

    # while manifests written with per-agent skills ignore them
    with_skill = tmp_path / "with-skill.yaml"
    with_skill.write_text(
        "apiVersion: openfactory/v1\n"
        "agents:\n"
        "  implementer:\n"
        "    skill: |\n"
        "      Old inline skill bodies are ignored.\n",
        encoding="utf-8",
    )
    assert set(load_manifest(with_skill).agents) == every_agent
