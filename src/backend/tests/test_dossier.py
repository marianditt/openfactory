"""The run dossier: per-round file exchange, memory, peers, and privacy.

ADR 0033. Every round's information travels as files under
`.openfactory/run/`; the argv prompt is constant boilerplate. These tests
pin the dossier's own contracts — the outbox archive, the per-run memory,
the peers' contracts, the per-role view file, the listing that never names
factory artifacts, the permission rules that scope the dossier per role,
and the git exclude that keeps it out of the run's commits.
"""

import subprocess
from pathlib import Path

import pytest

from openfactory.agents import dossier
from openfactory.agents.base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResultDone,
    AgentRole,
    AgentSend,
    ConflictReport,
    DelegateQuestion,
    DelegateResult,
    HumanAnswer,
)
from openfactory.agents.skills import AGENT_SKILLS
from openfactory.gate_reports import save_round
from openfactory.layout import LayoutError
from openfactory.models import CheckSpec, DelegateDecision, GateStep
from openfactory.views import is_factory_path, repo_listing


def _request(tmp_path: Path, **kwargs) -> AgentSend:
    fields: dict = {
        "task": "A reporting feature",
        "workspace": tmp_path,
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


def _outbox(tmp_path: Path, role: str, number: int, result) -> str:
    """Archive one round's result and return the outbox text."""
    return dossier.write_outbox(tmp_path, role, number, result).read_text(encoding="utf-8")


def test_outbox_records_questions_failures_and_targets(tmp_path: Path) -> None:
    question = AgentQuestion(
        agent=AgentRole.ORCHESTRATOR, question="Who resolves the conflict?"
    )
    body = _outbox(tmp_path, "orchestrator", 1, question)
    assert '"status": "question"' in body
    assert "the human" in body

    failure = AgentFailure(status="error", agent=AgentRole.TESTER, error="the agent failed")
    body = _outbox(tmp_path, "tester", 2, failure)
    assert '"status": "error"' in body
    assert "the round failed" in body

    # The orchestrator's target follows its validated decision.
    routed = _done(
        AgentRole.ORCHESTRATOR,
        summary="Delegated.",
        delegate=DelegateDecision(role="tester", brief="Write the tests."),
    )
    body = _outbox(tmp_path, "orchestrator", 3, routed)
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
    body = _outbox(tmp_path, "orchestrator", 4, committed)
    assert "commit, rebase, gates, and review" in body

    # A rejection returns to the hub; an approval goes to publication.
    rejected = _done(
        AgentRole.IMPLEMENTATION_REVIEWER,
        approved=False,
    )
    body = _outbox(tmp_path, "implementation_reviewer", 5, rejected)
    assert "the orchestrator" in body
    approved = _done(AgentRole.IMPLEMENTATION_REVIEWER, approved=True)
    body = _outbox(tmp_path, "implementation_reviewer", 6, approved)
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
    dossier.seed_memory(tmp_path, "implementation_reviewer")
    memory = tmp_path / dossier.DOSSIER_DIR / "implementation_reviewer" / "memory.md"
    seeded = memory.read_text(encoding="utf-8")
    assert "## Goal" in seeded
    assert "## Lessons" in seeded
    assert "Replace this file's whole content each round" in seeded

    memory.write_text("# Memory — implementation reviewer\n\nR1: rejected, evidence: diff.\n", encoding="utf-8")
    dossier.seed_memory(tmp_path, "implementation_reviewer")
    assert "R1: rejected" in memory.read_text(encoding="utf-8")


# ── peers ───────────────────────────────────────────────────────────────────


def test_peers_carry_the_delegates_contracts_only(tmp_path: Path) -> None:
    """The orchestrator relays to the tester and the implementer, so their
    contracts cross — verbatim, from the same constants the bundle injects.
    The implementation reviewer is a black box in both directions: its contract never
    crosses out."""
    dossier.write_peers(tmp_path)
    peers = tmp_path / dossier.DOSSIER_DIR / "orchestrator" / "peers"
    assert {path.name for path in peers.iterdir()} == {
        "README.md",
        "tester.md",
        "implementer.md",
    }
    assert (peers / "tester.md").read_text(encoding="utf-8") == AGENT_SKILLS["tester"]
    assert (peers / "implementer.md").read_text(encoding="utf-8") == (
        AGENT_SKILLS["implementer"]
    )
    assert not (peers / "implementation_reviewer.md").exists()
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

    dossier.write_view_md(workspace, "orchestrator", [])
    full = (workspace / dossier.DOSSIER_DIR / "orchestrator" / "view.md").read_text(
        encoding="utf-8"
    )
    assert "src/demo/app.py" in full
    assert "tests/test_app.py" in full
    assert "openfactory.yaml" in full

    dossier.write_view_md(workspace, "implementer", [])
    blind = (workspace / dossier.DOSSIER_DIR / "implementer" / "view.md").read_text(
        encoding="utf-8"
    )
    assert "src/demo/app.py" in blind
    assert "test_app.py" not in blind

    dossier.write_view_md(workspace, "tester", [])
    tests = (workspace / dossier.DOSSIER_DIR / "tester" / "view.md").read_text(
        encoding="utf-8"
    )
    assert "tests/test_app.py" in tests
    assert "Scaffolded test directories" in tests
    assert "src/demo/app.py" not in tests

    # A manifest broken mid-run names no barrier: the delegates' listing
    # fails instead of showing what it can no longer tell apart.
    (workspace / "openfactory.yaml").write_text("apps: [\n", encoding="utf-8")
    dossier.write_view_md(workspace, "orchestrator", [])
    for role in ("implementer", "tester"):
        with pytest.raises(LayoutError):
            dossier.write_view_md(workspace, role, [])


def test_who_learns_about_tools_and_checks(tmp_path: Path) -> None:
    """The tester learns how its tests run; the implementer, nothing of it."""
    (tmp_path / "mise.toml").write_text(
        '[tools]\nnode = "24"\nrust = { version = "1.90", profile = "minimal" }\n',
        encoding="utf-8",
    )
    (tmp_path / "mise.test.toml").write_text('[tools]\nninja = "1"\n', encoding="utf-8")
    request = AgentSend(
        task="x",
        brief="y",
        workspace=tmp_path,
        checks=[CheckSpec(name="unit", command="make test")],
    )
    views = {}
    for role in (AgentRole.ORCHESTRATOR, AgentRole.TESTER, AgentRole.IMPLEMENTER):
        dossier.prepare_round(tmp_path, role, request.for_role(role))
        views[role] = (tmp_path / dossier.DOSSIER_DIR / role / "view.md").read_text(
            encoding="utf-8"
        )

    assert "- unit (in `.`): `make test`" in views[AgentRole.ORCHESTRATOR]
    assert "- unit (in `.`): `make test`" in views[AgentRole.TESTER]
    assert "- node 24\n- rust 1.90" in views[AgentRole.TESTER]
    assert "make test" not in views[AgentRole.IMPLEMENTER]
    assert "mise.test.toml" not in views[AgentRole.IMPLEMENTER]
    assert "mise.toml" in views[AgentRole.IMPLEMENTER]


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


def test_a_view_carries_only_the_roles_own_dossier(tmp_path: Path) -> None:
    """The prompt and the own directory cross into the view; only the memory
    file comes back."""
    workspace, view = tmp_path / "ws", tmp_path / "view"
    workspace.mkdir()
    view.mkdir()
    dossier.prepare_round(workspace, "tester", _request(workspace, brief="Cover it."))
    dossier.prepare_round(workspace, "implementer", _request(workspace, brief="Build it."))

    dossier.publish_round(workspace, "implementer", view)

    run = view / dossier.DOSSIER_DIR
    assert sorted(path.name for path in run.iterdir()) == ["implementer", "prompt.md"]
    (run / "implementer" / "memory.md").write_text("R1: learned", encoding="utf-8")
    (run / "implementer" / "view.md").write_text("tampered", encoding="utf-8")
    dossier.collect_memory(workspace, "implementer", view)
    own = workspace / dossier.DOSSIER_DIR / "implementer"
    assert (own / "memory.md").read_text(encoding="utf-8") == "R1: learned"
    assert "tampered" not in (own / "view.md").read_text(encoding="utf-8")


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


# ── inbox ───────────────────────────────────────────────────────────────────


def test_the_prompt_is_short_and_names_the_role_the_skill_and_the_inbox() -> None:
    """A round's input travels as files, so no input can hit the exec limit."""
    prompt = dossier.frame_prompt("orchestrator", 7)
    assert prompt.startswith("You are the OpenFactory orchestrator.")
    assert dossier.SKILL_FILE in prompt
    assert ".openfactory/run/orchestrator/frames/0007-inbox.md" in prompt
    assert len(prompt) < 500


def test_a_fresh_conversation_is_told_where_its_history_is(tmp_path: Path) -> None:
    """After a switch to another model nothing is left of the conversation."""
    dossier.prepare_round(tmp_path, "implementer", _request(tmp_path, brief="B"), newcomer=True)
    dossier.prepare_round(tmp_path, "implementer", _request(tmp_path, brief="B"), newcomer=True)
    frames = tmp_path / dossier.DOSSIER_DIR / "implementer" / "frames"
    assert "You are taking over" not in (frames / "0001-inbox.md").read_text(encoding="utf-8")
    assert "You are taking over" in (frames / "0002-inbox.md").read_text(encoding="utf-8")


def test_unfinished_work_is_listed_for_the_next_attempt(tmp_path: Path) -> None:
    inbox = dossier.write_inbox(
        tmp_path, "implementer", 1, _request(tmp_path, brief="B", unfinished=["src/a.py"])
    ).read_text(encoding="utf-8")
    assert "Unfinished work" in inbox
    assert "- `src/a.py`" in inbox


def test_frames_carry_no_timestamps_only_round_numbers(tmp_path: Path) -> None:
    """The round number in the filename and header is the only ordering mark."""
    inbox = dossier.write_inbox(tmp_path, "tester", 3, _request(tmp_path, brief="Write tests."))
    assert inbox.name == "0003-inbox.md"
    body = inbox.read_text(encoding="utf-8")
    assert body.splitlines()[0] == "# Inbox — round 3 — tester"
    assert "T" not in body.splitlines()[0]  # no timestamp fragment rides the header


def test_round_numbers_count_each_inbox_on_disk(tmp_path: Path) -> None:
    """The frames directory is the round counter — every send of the role
    writes exactly one inbox, corrections and clarifications included."""
    assert dossier.next_round(tmp_path, "orchestrator") == 1
    dossier.write_inbox(tmp_path, "orchestrator", 1, _request(tmp_path))
    assert dossier.next_round(tmp_path, "orchestrator") == 2
    dossier.write_inbox(tmp_path, "orchestrator", 7, _request(tmp_path))
    assert dossier.next_round(tmp_path, "orchestrator") == 8
    # Each role counts its own frames alone.
    assert dossier.next_round(tmp_path, "tester") == 1


def test_delegate_inboxes_carry_the_brief_and_the_reply(tmp_path: Path) -> None:
    inbox = dossier.write_inbox(
        tmp_path,
        "tester",
        1,
        _request(
            tmp_path,
            brief="Write the falsifying tests for the report module.",
            answer="Cover the demo module",
        ),
    )
    text = inbox.read_text(encoding="utf-8")
    assert "## The brief" in text
    assert "Write the falsifying tests for the report module." in text
    assert "## The human's reply" in text
    assert "Cover the demo module" in text
    # The protocol lives in the skill alone; the inbox frames the round.
    assert "OPENFACTORY_RESULT" not in text
    # No reply: the section is absent entirely, and the task never crosses
    # into a delegate's inbox — the brief is the instruction, prompt.md
    # the context around it.
    plain = dossier.write_inbox(
        tmp_path, "implementer", 2, _request(tmp_path, brief="Implement the module.")
    )
    body = plain.read_text(encoding="utf-8")
    assert "## The human's reply" not in body
    assert "A reporting feature" not in body


def test_orchestrator_inboxes_carry_the_routing_contract(tmp_path: Path) -> None:
    task = dossier.write_inbox(tmp_path, "orchestrator", 1, _request(tmp_path))
    body = task.read_text(encoding="utf-8")
    assert "## Task" in body
    assert "A reporting feature" in body
    assert "delegate to the tester or the implementer" in " ".join(body.split()).lower()

    lint = GateStep(name="lint", passed=False, exit_code=1)
    gate = save_round(tmp_path, "checks", [(lint, "E501")])
    check = dossier.write_inbox(
        tmp_path, "orchestrator", 2, _request(tmp_path, check_report=gate.id)
    )
    body = check.read_text(encoding="utf-8")
    assert "## Check report" in body
    assert "lint: failed with exit code 1" in body
    assert "static checks failed" in body.lower()
    assert "only as behavior" in " ".join(body.split())

    rejection = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        3,
        _request(tmp_path, review_feedback="tester: tighten the test\nimplementer: none"),
    )
    body = rejection.read_text(encoding="utf-8")
    assert "## Review feedback" in body
    assert "implementation reviewer's verdict: the change was rejected" in body
    assert "tester: tighten the test" in body

    conflict = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        4,
        _request(
            tmp_path,
            conflict_report=ConflictReport(
                base_branch="main",
                base_sha="abc",
                head_sha="def",
                conflicts=["app.py"],
                output="conflict",
            ),
        ),
    )
    body = conflict.read_text(encoding="utf-8")
    assert "## Rebase conflict" in body
    assert "Base branch: main" in body
    assert "abc" in body
    assert "def" in body
    assert "app.py" in body
    assert "committing is not available" in " ".join(body.split()).lower()


def test_conflict_inbox_falls_back_gracefully_on_missing_fields(tmp_path: Path) -> None:
    inbox = dossier.write_inbox(
        tmp_path, "orchestrator", 1, _request(tmp_path, conflict_report=ConflictReport())
    )
    body = " ".join(inbox.read_text(encoding="utf-8").split())
    assert "Base branch: the configured base branch" in body
    assert "unknown" in body
    assert "- (none reported)" in body
    assert "The rebase reported no further diagnostics." in body


def test_orchestrator_inboxes_carry_the_delegate_report_back(tmp_path: Path) -> None:
    """The previous delegate's result reaches only the orchestrator's inboxes.

    The section names the role, its summary, and its changed paths — all the
    orchestrator ever sees of that round — and appears on every round type.
    Without a result there is no section, and a delegate's inbox never
    carries one: the barrier is structural.
    """
    result = DelegateResult(
        role="tester",
        summary="Wrote the falsifying tests for the report module.",
        changed_files=["tests/test_factory_report.py"],
    )

    initial = dossier.write_inbox(
        tmp_path, "orchestrator", 1, _request(tmp_path, delegate_result=result)
    )
    body = initial.read_text(encoding="utf-8")
    assert "## The previous delegate round" in body
    assert "Role: tester" in body
    assert "Wrote the falsifying tests for the report module." in body
    assert "tests/test_factory_report.py" in body

    conflict = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        2,
        _request(
            tmp_path,
            conflict_report=ConflictReport(base_branch="main", conflicts=["app.py"]),
            delegate_result=result,
        ),
    )
    assert "## The previous delegate round" in conflict.read_text(encoding="utf-8")

    bare = dossier.write_inbox(tmp_path, "orchestrator", 3, _request(tmp_path))
    assert "## The previous delegate round" not in bare.read_text(encoding="utf-8")

    brief = dossier.write_inbox(
        tmp_path, "implementer", 1, _request(tmp_path, brief="Implement the module.")
    )
    assert "## The previous delegate round" not in brief.read_text(encoding="utf-8")


def test_a_delegate_question_reaches_the_orchestrator_alone(tmp_path: Path) -> None:
    asked = DelegateQuestion(
        role="tester", question="Which props?\n## Not a heading", changed_files=["tests/a.py"]
    )
    request = _request(tmp_path, open_question=asked, answer="Any", brief="Test it.")

    body = dossier.write_inbox(tmp_path, "orchestrator", 1, request).read_text(encoding="utf-8")
    assert "## The tester's open question" in body
    assert "> Which props?" in body
    assert "\n## Not a heading" not in body
    assert "- tests/a.py" in body
    assert "committing is not available" in body

    for role in AgentRole:
        crossed = request.for_role(role)
        assert (crossed.open_question is None) is (role != AgentRole.ORCHESTRATOR)
    # What the human said reaches a delegate only as the orchestrator's brief.
    for role in (AgentRole.TESTER, AgentRole.IMPLEMENTER):
        assert request.for_role(role).answer is None


@pytest.mark.parametrize(
    ("role", "receiver"),
    [("tester", "orchestrator"), ("implementer", "orchestrator"), ("orchestrator", "human"),
     ("implementation_reviewer", "human"), ("planner", "human"), ("plan_reviewer", "human")],
)
def test_the_outbox_names_who_a_question_goes_to(tmp_path: Path, role: str, receiver: str) -> None:
    outbox = dossier.write_outbox(tmp_path, role, 1, AgentQuestion(agent=role, question="Q?"))
    delivered = outbox.read_text(encoding="utf-8").split("## Delivered to")[1]
    assert f"the {receiver}" in delivered.split("##")[0]


def test_implementation_reviewer_inbox_carries_the_diff_and_the_authoritative_prompt(
    tmp_path: Path,
) -> None:
    diff = "diff --git a/src/demo/factory_report.py b/src/demo/factory_report.py"
    inbox = dossier.write_inbox(tmp_path, "implementation_reviewer", 3, _request(tmp_path, diff=diff))
    body = inbox.read_text(encoding="utf-8")

    assert "## The run's diff" in body
    assert diff in body
    assert "authoritative" in body
    # No brief, gate report, or delegate conversation crosses in.
    assert "## The brief" not in body
    assert "## Check report" not in body
    assert "## The previous delegate round" not in body

    plain = dossier.write_inbox(tmp_path, "implementation_reviewer", 4, _request(tmp_path, diff=""))
    assert "(the run changed nothing)" in plain.read_text(encoding="utf-8")


def test_implementation_reviewer_inbox_carries_every_human_answer_in_order(tmp_path: Path) -> None:
    answers = [
        HumanAnswer(
            asker="orchestrator", question="Pin by checksum?", answer="No.\n## Not a heading"
        ),
        HumanAnswer(asker="tester", question="Which error code?", answer="Use 422."),
    ]
    inbox = dossier.write_inbox(
        tmp_path, "implementation_reviewer", 1, _request(tmp_path, diff="diff", human_answers=answers)
    )
    body = inbox.read_text(encoding="utf-8")

    parts = [
        "## What the human answered in this run",
        "Asked by the orchestrator",
        "> Pin by checksum?",
        "> No.",
        "Asked by the tester",
        "> Which error code?",
        "> Use 422.",
        "## The run's diff",
    ]
    positions = [body.index(part) for part in parts]
    assert positions == sorted(positions)
    # Quoted, so nothing in an answer passes for a section of the inbox.
    assert "\n## Not a heading" not in body


def test_only_the_implementation_reviewer_receives_the_human_answers(tmp_path: Path) -> None:
    """An answer can name tests or source, so it never crosses to a delegate."""
    answers = [HumanAnswer(asker="tester", question="Q", answer="A")]
    request = _request(tmp_path, human_answers=answers)

    assert request.for_role(AgentRole.IMPLEMENTATION_REVIEWER).human_answers == answers
    for role in (
        AgentRole.TESTER,
        AgentRole.IMPLEMENTER,
        AgentRole.PLANNER,
        AgentRole.PLAN_REVIEWER,
    ):
        assert request.for_role(role).human_answers == []


def test_planner_inbox_carries_the_interview_rounds(tmp_path: Path) -> None:
    first = dossier.write_inbox(tmp_path, "planner", 1, _request(tmp_path))
    body = first.read_text(encoding="utf-8")
    assert "## The idea" in body
    assert "A reporting feature" in body
    assert "begins your interview" in body

    second = dossier.write_inbox(
        tmp_path, "planner", 2, _request(tmp_path, answer="Target the demo area")
    )
    body = second.read_text(encoding="utf-8")
    assert "## The human's reply" in body
    assert "Target the demo area" in body
    assert "## The idea" in body


def test_correction_rides_its_own_inbox_section(tmp_path: Path) -> None:
    """A protocol correction is factory voice, never the human's (ADR 0032).

    The original round's input follows the correction, and a human note
    riding the answer keeps its own section beside it.
    """
    inbox = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        2,
        _request(
            tmp_path,
            correction=(
                "no usable delegate decision\n\n"
                "Reply with a single valid OPENFACTORY_RESULT line."
            ),
            answer="A note from the human",
        ),
    )
    body = inbox.read_text(encoding="utf-8")
    assert "## Protocol correction" in body
    assert "no usable delegate decision" in body
    assert "## The human's reply" in body
    assert "A note from the human" in body
    assert "## Task" in body
    assert body.index("## Protocol correction") < body.index("## The human's reply")
