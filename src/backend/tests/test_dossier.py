"""The run dossier: per-round file exchange, memory, peers, and privacy.

ADR 0033. Every round's information travels as files under
`.openfactory/run/`; the argv prompt is constant boilerplate. These tests
pin the dossier's own contracts — the outbox archive, the per-run memory,
the peers' contracts, the per-role view file, the listing that never names
factory artifacts, the permission rules that scope the dossier per role,
and the git exclude that keeps it out of the run's commits.
"""

import json
import subprocess
from pathlib import Path

from openfactory.agents.base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResultDone,
    AgentRole,
    AgentSend,
)
from openfactory.config import Settings
from openfactory.models import DelegateDecision
from openfactory.opencode import dossier
from openfactory.opencode.bundle import FACTORY_AGENT_SKILLS, write_bundle
from openfactory.views import is_factory_path, repo_listing


def _request(tmp_path: Path, **kwargs) -> AgentSend:
    fields: dict = {
        "task": "A reporting feature",
        "workspace": tmp_path,
        "repo_context": "Files:\n- a.py",
        "run_id": "run_1",
    }
    fields.update(kwargs)
    return AgentSend(**fields)


def _done(role: AgentRole, **payload) -> AgentDone:
    return AgentDone(
        agent=role,
        payload=AgentResultDone(agent=role, **payload),
    )


# ── outbox ──────────────────────────────────────────────────────────────────


def test_outbox_archives_the_result_target_and_memory_snapshot(
    tmp_path: Path,
) -> None:
    """The outbox is the factory's archive of what the agent sent — never a
    file the agent writes — completed by the memory it left behind."""
    dossier.seed_memory(tmp_path, "tester")
    memory = tmp_path / dossier.DOSSIER_DIR / "tester" / "memory.md"
    memory.write_text(
        "# Memory — tester\n\nCovered the empty-input path (R1).\n", encoding="utf-8"
    )

    outbox = dossier.write_outbox(
        tmp_path, "tester", 1, _done(AgentRole.TESTER, summary="Wrote three tests.")
    )
    assert outbox.name == "0001-outbox.md"
    body = outbox.read_text(encoding="utf-8")
    assert body.splitlines()[0] == "# Outbox — round 1 — tester"
    assert "OPENFACTORY_RESULT:" in body
    assert '"status": "done"' in body
    assert "Wrote three tests." in body
    assert "## Delivered to" in body
    assert "the orchestrator" in body
    assert "## Memory after this round" in body
    assert "Covered the empty-input path (R1)." in body
    # No timestamp rides the archive — the round number is the only mark.
    assert body.splitlines()[0] == "# Outbox — round 1 — tester"


def test_outbox_records_questions_failures_and_targets(tmp_path: Path) -> None:
    question = AgentQuestion(
        agent=AgentRole.ORCHESTRATOR, question="Who resolves the conflict?"
    )
    body = dossier.write_outbox(tmp_path, "orchestrator", 1, question).read_text(
        encoding="utf-8"
    )
    assert '"status": "question"' in body
    assert "the human" in body

    failure = AgentFailure(status="error", agent=AgentRole.TESTER, error="the agent failed")
    body = dossier.write_outbox(tmp_path, "tester", 2, failure).read_text(encoding="utf-8")
    assert '"status": "error"' in body
    assert "the round failed" in body

    # The orchestrator's target follows its validated decision.
    routed = _done(
        AgentRole.ORCHESTRATOR,
        summary="Delegated.",
        delegate=DelegateDecision(role="tester", brief="Write the tests."),
    )
    body = dossier.write_outbox(tmp_path, "orchestrator", 3, routed).read_text(
        encoding="utf-8"
    )
    assert "the tester" in body
    committed = _done(
        AgentRole.ORCHESTRATOR,
        summary="Done.",
        delegate=DelegateDecision(
            role="commit",
            commit={
                "message": "Add the gate",
                "version": "minor",
                "mr_title": "Add the gate",
                "mr_description": "Adds the gate.",
            },
        ),
    )
    body = dossier.write_outbox(tmp_path, "orchestrator", 4, committed).read_text(
        encoding="utf-8"
    )
    assert "commit, rebase, gates, and review" in body

    # A rejection returns to the hub; an approval goes to publication.
    rejected = _done(
        AgentRole.REVIEWER,
        approved=False,
    )
    body = dossier.write_outbox(tmp_path, "reviewer", 5, rejected).read_text(
        encoding="utf-8"
    )
    assert "the orchestrator" in body
    approved = _done(AgentRole.REVIEWER, approved=True)
    body = dossier.write_outbox(tmp_path, "reviewer", 6, approved).read_text(
        encoding="utf-8"
    )
    assert "publication" in body


def test_append_outbox_facts_complete_the_round_record(tmp_path: Path) -> None:
    """The graph appends what it derives — the changed paths the agent never
    reports — to the round's outbox, always the most recent one."""
    done = _done(AgentRole.TESTER, summary="Wrote tests.")
    first = dossier.write_outbox(tmp_path, "tester", 1, done)
    dossier.append_outbox_facts(
        tmp_path, "tester", "Changed files (derived by the factory)", ["tests/test_x.py"]
    )
    assert "## Changed files (derived by the factory)" in first.read_text(encoding="utf-8")
    assert "- tests/test_x.py" in first.read_text(encoding="utf-8")

    dossier.write_outbox(tmp_path, "tester", 2, done)
    dossier.append_outbox_facts(
        tmp_path, "tester", "Changed files (derived by the factory)", []
    )
    second = (tmp_path / dossier.DOSSIER_DIR / "tester" / "frames" / "0002-outbox.md")
    assert "- (none)" in second.read_text(encoding="utf-8")
    assert first.read_text(encoding="utf-8").count("Changed files") == 1


# ── memory ──────────────────────────────────────────────────────────────────


def test_memory_is_seeded_once_and_never_overwritten(tmp_path: Path) -> None:
    """The factory seeds the skeleton on the role's first round; from there
    the file is the agent's alone, fully replaced by it every round."""
    dossier.seed_memory(tmp_path, "reviewer")
    memory = tmp_path / dossier.DOSSIER_DIR / "reviewer" / "memory.md"
    seeded = memory.read_text(encoding="utf-8")
    assert "## Goal" in seeded
    assert "## Lessons" in seeded
    assert "Replace this file's whole content each round" in seeded

    memory.write_text("# Memory — reviewer\n\nR1: rejected, evidence: diff.\n", encoding="utf-8")
    dossier.seed_memory(tmp_path, "reviewer")
    assert "R1: rejected" in memory.read_text(encoding="utf-8")


# ── peers ───────────────────────────────────────────────────────────────────


def test_peers_carry_the_delegates_contracts_only(tmp_path: Path) -> None:
    """The orchestrator relays to the tester and the implementer, so their
    contracts cross — verbatim, from the same constants the bundle injects.
    The reviewer is a black box in both directions: its contract never
    crosses out."""
    dossier.write_peers(tmp_path)
    peers = tmp_path / dossier.DOSSIER_DIR / "orchestrator" / "peers"
    assert {path.name for path in peers.iterdir()} == {
        "README.md",
        "tester.md",
        "implementer.md",
    }
    assert (peers / "tester.md").read_text(encoding="utf-8") == FACTORY_AGENT_SKILLS["tester"]
    assert (peers / "implementer.md").read_text(encoding="utf-8") == (
        FACTORY_AGENT_SKILLS["implementer"]
    )
    assert not (peers / "reviewer.md").exists()
    assert "black box" not in (peers / "README.md").read_text(encoding="utf-8").lower()


# ── the per-send dossier ────────────────────────────────────────────────────


def test_prepare_round_writes_the_whole_dossier(tmp_path: Path) -> None:
    workspace = tmp_path
    (workspace / "src").mkdir()
    (workspace / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "README.md").write_text("# demo\n", encoding="utf-8")

    request = _request(workspace, brief="Implement the report module.")
    assert dossier.prepare_round(workspace, "implementer", request) == 1

    prompt_md = workspace / dossier.DOSSIER_DIR / "prompt.md"
    assert prompt_md.read_text(encoding="utf-8").startswith("# The prompt for this run")
    assert "A reporting feature" in prompt_md.read_text(encoding="utf-8")

    view = (workspace / dossier.DOSSIER_DIR / "implementer" / "view.md").read_text(
        encoding="utf-8"
    )
    assert view.startswith("# Your view — implementer")
    assert "src/app.py" in view

    memory = workspace / dossier.DOSSIER_DIR / "implementer" / "memory.md"
    assert "## Lessons" in memory.read_text(encoding="utf-8")

    inbox = workspace / dossier.DOSSIER_DIR / "implementer" / "frames" / "0001-inbox.md"
    assert "## The brief" in inbox.read_text(encoding="utf-8")

    # Peers are the orchestrator's alone.
    assert not (workspace / dossier.DOSSIER_DIR / "orchestrator").exists()

    # The next round numbers itself from the frames on disk, and the
    # agent's memory survives the rewrite.
    memory.write_text("# Memory — implementer\n\nDid R1.\n", encoding="utf-8")
    assert dossier.prepare_round(workspace, "implementer", request) == 2
    assert "Did R1." in memory.read_text(encoding="utf-8")
    assert (workspace / dossier.DOSSIER_DIR / "implementer" / "frames" / "0002-inbox.md").is_file()


def test_view_md_projects_each_roles_view(tmp_path: Path) -> None:
    """The view file is recomputed from the live workspace per send, with
    the role's exact projection: full for the read-only roles, blind to the
    declared test paths for the implementer, those paths alone for the
    tester."""
    workspace = tmp_path
    (workspace / "src" / "demo").mkdir(parents=True)
    (workspace / "src" / "demo" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "tests").mkdir()
    (workspace / "tests" / "test_app.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (workspace / "openfactory.yaml").write_text(
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  demo:\n"
        "    path: src/demo\n"
        "    tests:\n"
        "      - tests/**\n",
        encoding="utf-8",
    )

    dossier.write_view_md(workspace, "orchestrator")
    full = (workspace / dossier.DOSSIER_DIR / "orchestrator" / "view.md").read_text(
        encoding="utf-8"
    )
    assert "src/demo/app.py" in full
    assert "tests/test_app.py" in full
    assert "openfactory.yaml" in full

    dossier.write_view_md(workspace, "implementer")
    blind = (workspace / dossier.DOSSIER_DIR / "implementer" / "view.md").read_text(
        encoding="utf-8"
    )
    assert "src/demo/app.py" in blind
    assert "test_app.py" not in blind

    dossier.write_view_md(workspace, "tester")
    tests = (workspace / dossier.DOSSIER_DIR / "tester" / "view.md").read_text(
        encoding="utf-8"
    )
    assert "tests/test_app.py" in tests
    assert "Scaffolded test directories" in tests
    assert "src/demo/app.py" not in tests

    # A manifest broken mid-run degrades to the empty registry — parse
    # only, exactly like the bulk tool's scope, never a mid-run crash.
    (workspace / "openfactory.yaml").write_text("apps: [\n", encoding="utf-8")
    dossier.write_view_md(workspace, "tester")
    degraded = (workspace / dossier.DOSSIER_DIR / "tester" / "view.md").read_text(
        encoding="utf-8"
    )
    assert "no test files exist yet" in degraded


def test_repo_listing_skips_factory_artifacts_but_keeps_the_manifest(
    tmp_path: Path,
) -> None:
    """The dossier's accumulating frames would crowd the 120-entry listing
    until the repository disappeared from it; the listing names repository
    content only. The manifest is the repository's own file — naming it is
    allowed for every role, reading it is gated by the role views."""
    workspace = tmp_path
    (workspace / "src").mkdir()
    (workspace / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (workspace / "openfactory.yaml").write_text("apps: []\n", encoding="utf-8")
    (workspace / "AGENTS.md").write_text("# agents\n", encoding="utf-8")
    (workspace / "opencode.json").write_text("{}", encoding="utf-8")
    (workspace / ".opencode").mkdir()
    (workspace / ".opencode" / "SKILL.md").write_text("skill\n", encoding="utf-8")
    run_dir = workspace / ".openfactory" / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "prompt.md").write_text("p\n", encoding="utf-8")
    (run_dir / "tester" / "frames").mkdir(parents=True)
    (run_dir / "tester" / "frames" / "0001-inbox.md").write_text("in\n", encoding="utf-8")

    listing = repo_listing(workspace)
    assert "src/app.py" in listing
    assert "openfactory.yaml" in listing
    assert "AGENTS.md" not in listing
    assert "opencode.json" not in listing
    assert "SKILL.md" not in listing
    assert "prompt.md" not in listing
    assert "0001-inbox.md" not in listing


# ── privacy and git isolation ───────────────────────────────────────────────


def test_write_bundle_scopes_the_dossier_per_role(tmp_path: Path) -> None:
    """Foreign roles' directories are unreadable; the own memory file is the
    one writable path under the dossier — carved out after every deny, so
    last-match-wins grants exactly that and nothing else."""
    settings = Settings(_env_file=None)
    roles = ("implementer", "tester", "orchestrator", "reviewer", "planner")
    for agent in roles:
        workspace = tmp_path / f"ws-{agent}"
        workspace.mkdir()
        write_bundle(workspace, settings, agent=agent)
        config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
        permissions = config["permissions"]
        denies = {
            (entry["action"], entry["resource"])
            for entry in permissions
            if entry["effect"] == "deny"
        }
        for other in roles:
            if other != agent:
                assert ("read", f".openfactory/run/{other}/**") in denies
        assert ("edit", ".openfactory/**") in denies
        memory_allow = {
            "action": "edit",
            "resource": f".openfactory/run/{agent}/memory.md",
            "effect": "allow",
        }
        assert memory_allow in permissions
        # Ordered rules, last match wins: the allow must follow the denies.
        assert permissions.index(memory_allow) > next(
            i
            for i, entry in enumerate(permissions)
            if (entry["action"], entry["resource"]) == ("edit", ".openfactory/**")
        )
        if agent in ("orchestrator", "reviewer", "planner"):
            blanket = {"action": "edit", "resource": "*", "effect": "deny"}
            assert permissions.index(memory_allow) > permissions.index(blanket)


def test_the_repository_exclude_keeps_the_dossier_out_of_commits(
    tmp_path: Path,
) -> None:
    """`git add -A` stages the repository's change and never the dossier:
    the exclude line is the commit-side guard, `is_factory_path` the
    derivation-side one."""
    from openfactory.connectors.repos import _EXCLUDE_LINES, _write_exclude

    assert ".openfactory/\n" in _EXCLUDE_LINES
    assert is_factory_path(".openfactory/run/tester/memory.md")
    assert is_factory_path(".openfactory/run/orchestrator/frames/0007-inbox.md")

    workspace = tmp_path / "ws"
    workspace.mkdir()
    subprocess.run(["git", "init", "-q", str(workspace)], check=True)
    _write_exclude(workspace)
    (workspace / "src").mkdir()
    (workspace / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    memory = workspace / ".openfactory" / "run" / "tester" / "memory.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("# Memory — tester\n\nR1: covered empty input.\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(workspace), "add", "-A"], check=True)
    staged = subprocess.run(
        ["git", "-C", str(workspace), "diff", "--cached", "--name-only"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "src/app.py" in staged
    assert ".openfactory" not in staged
