"""The run dossier: per-round file exchange, memory, peers, and privacy.

ADR 0033. Every round's information travels as files under
`.openfactory/run/`; the argv prompt is constant boilerplate. These tests
pin the dossier's own contracts — the received messages, the per-run memory,
the peers' contracts, the per-role view file, the listing that never names
factory artifacts, the permission rules that scope the dossier per role,
and the git exclude that keeps it out of the run's commits.
"""

from pathlib import Path

import pytest

from openfactory.agents import dossier
from openfactory.agents.base import AgentSend, ConflictReport, HumanAnswer
from openfactory.agents.skills import AGENT_SKILLS
from openfactory.gate_reports import save_round
from openfactory.layout import LayoutError
from openfactory.messages import Message
from openfactory.models import AgentRole, CheckSpec, GateStep
from openfactory.testing.agents import finished, hand_in, question, rejection, task_for
from openfactory.views import repo_listing


def _request(tmp_path: Path, **kwargs) -> AgentSend:
    fields: dict = {
        "task": "A reporting feature",
        "workspace": tmp_path,
        "run_id": "run_1",
    }
    fields.update(kwargs)
    return AgentSend(**fields)


def _received(tmp_path: Path, step: int, role: AgentRole, call: tuple) -> dict[str, Message]:
    """What `role` handed in with `call` in its step, by the file it lies in."""
    message = hand_in(role, _request(tmp_path, step=step), call)
    return {f"{step:04d}-{role}/out/{message.type}.json": message}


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

    given = _received(tmp_path, 2, AgentRole.ORCHESTRATOR, task_for("implementer", "Build it"))
    request = _request(workspace, received=given)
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
    # It names the file the task lies in, and never repeats the content.
    assert (
        "- `.openfactory/run/implementer/steps/0002-orchestrator/out/task.json`: your task"
        in inbox.read_text(encoding="utf-8")
    )
    assert "Build it" not in inbox.read_text(encoding="utf-8")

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
    dossier.prepare_round(workspace, "tester", _request(workspace))
    dossier.prepare_round(workspace, "implementer", _request(workspace))

    task = tmp_path / "task.json"
    task.write_text('{"goal": "Build it"}', encoding="utf-8")

    dossier.publish_round(
        workspace, "implementer", view, {"0001-orchestrator/out/task.json": task}
    )

    run = view / dossier.DOSSIER_DIR
    assert sorted(path.name for path in run.iterdir()) == ["implementer", "prompt.md"]
    # A message arrives unchanged, under the name the inbox gives.
    copy = view / dossier.step_relpath("implementer", "0001-orchestrator/out/task.json")
    assert copy.read_bytes() == task.read_bytes()
    (run / "implementer" / "memory.md").write_text("R1: learned", encoding="utf-8")
    (run / "implementer" / "view.md").write_text("tampered", encoding="utf-8")
    assert dossier.collect_memory(workspace, "implementer", view) == "R1: learned"
    own = workspace / dossier.DOSSIER_DIR / "implementer"
    assert (own / "memory.md").read_text(encoding="utf-8") == "R1: learned"
    assert "tampered" not in (own / "view.md").read_text(encoding="utf-8")


# ── inbox ───────────────────────────────────────────────────────────────────


def test_the_prompt_is_short_and_names_the_role_the_skill_and_the_inbox() -> None:
    """A round's input travels as files, so no input can hit the exec limit."""
    prompt = dossier.frame_prompt("orchestrator", 7, ["factory_send_task", "factory_ask"])
    assert prompt.startswith("You are the OpenFactory orchestrator.")
    assert dossier.SKILL_FILE in prompt
    assert ".openfactory/run/orchestrator/frames/0007-inbox.md" in prompt
    assert "one of these tools: factory_send_task, factory_ask." in prompt
    assert len(prompt) < 500


def test_a_fresh_conversation_is_told_where_its_history_is(tmp_path: Path) -> None:
    """After a switch to another model nothing is left of the conversation."""
    dossier.prepare_round(tmp_path, "implementer", _request(tmp_path), newcomer=True)
    dossier.prepare_round(tmp_path, "implementer", _request(tmp_path), newcomer=True)
    frames = tmp_path / dossier.DOSSIER_DIR / "implementer" / "frames"
    assert "You are taking over" not in (frames / "0001-inbox.md").read_text(encoding="utf-8")
    assert "You are taking over" in (frames / "0002-inbox.md").read_text(encoding="utf-8")


def test_unfinished_work_is_listed_for_the_next_attempt(tmp_path: Path) -> None:
    inbox = dossier.write_inbox(
        tmp_path, "implementer", 1, _request(tmp_path, unfinished=["src/a.py"])
    ).read_text(encoding="utf-8")
    assert "Unfinished work" in inbox
    assert "- `src/a.py`" in inbox


def test_frames_carry_no_timestamps_only_round_numbers(tmp_path: Path) -> None:
    """The round number in the filename and header is the only ordering mark."""
    inbox = dossier.write_inbox(tmp_path, "tester", 3, _request(tmp_path))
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


def test_a_delegate_inbox_names_its_task_and_nothing_else(tmp_path: Path) -> None:
    """The prompt stays in prompt.md, and the human's words reach a delegate only
    through its task."""
    given = _received(tmp_path, 3, AgentRole.ORCHESTRATOR, task_for("tester", "Test it"))
    given |= _received(tmp_path, 2, AgentRole.IMPLEMENTER, finished("Built it"))
    request = _request(tmp_path, received=given, answer="Cover the demo module")

    inbox = dossier.write_inbox(tmp_path, "tester", 1, request.for_role(AgentRole.TESTER))
    text = inbox.read_text(encoding="utf-8")
    assert "steps/0003-orchestrator/out/task.json`: your task" in text
    assert "0002-implementer" not in text
    assert "A reporting feature" not in text
    assert "Cover the demo module" not in text


def test_a_task_never_reaches_the_other_delegate(tmp_path: Path) -> None:
    given = _received(tmp_path, 3, AgentRole.ORCHESTRATOR, task_for("tester", "Test it"))
    request = _request(tmp_path, received=given)
    assert request.for_role(AgentRole.TESTER).received == given
    assert request.for_role(AgentRole.IMPLEMENTER).received == {}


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

    rejection_inbox = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        3,
        _request(
            tmp_path,
            received=_received(
                tmp_path,
                9,
                AgentRole.IMPLEMENTATION_REVIEWER,
                rejection({"tester": "Tighten the test"}),
            ),
        ),
    )
    body = rejection_inbox.read_text(encoding="utf-8")
    assert "implementation reviewer's verdict: the change was rejected" in body
    assert "out/result.json`: the implementation reviewer's result" in body


def test_a_conflict_inbox_names_the_base_and_the_files(tmp_path: Path) -> None:
    conflict = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        1,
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


def test_every_orchestrator_inbox_names_the_delegates_result(tmp_path: Path) -> None:
    given = _received(tmp_path, 4, AgentRole.TESTER, finished("Wrote the tests"))
    conflict = ConflictReport(base_branch="main", conflicts=["app.py"])
    for number, extra in enumerate(({}, {"conflict_report": conflict}), start=1):
        request = _request(tmp_path, received=given, **extra)
        body = dossier.write_inbox(tmp_path, "orchestrator", number, request).read_text(
            encoding="utf-8"
        )
        assert "steps/0004-tester/out/result.json`: the tester's result" in body

    bare = dossier.write_inbox(tmp_path, "orchestrator", 3, _request(tmp_path))
    assert "Read these files first" not in bare.read_text(encoding="utf-8")


def test_a_delegate_question_reaches_the_orchestrator_alone(tmp_path: Path) -> None:
    given = _received(tmp_path, 4, AgentRole.TESTER, question("Which props?"))
    request = _request(
        tmp_path, received=given, changed_before_asking=["tests/a.py"], answer="Any"
    )

    body = dossier.write_inbox(tmp_path, "orchestrator", 1, request).read_text(encoding="utf-8")
    assert "steps/0004-tester/out/question.json`: the tester's open question" in body
    assert "## The tester's open question" in body
    assert "- tests/a.py" in body
    assert "committing is not available" in body

    for role in AgentRole:
        crossed = request.for_role(role)
        assert (crossed.open_question is None) is (role != AgentRole.ORCHESTRATOR)
        assert bool(crossed.changed_before_asking) is (role == AgentRole.ORCHESTRATOR)
    # What the human said reaches a delegate only in the orchestrator's task.
    for role in (AgentRole.TESTER, AgentRole.IMPLEMENTER):
        assert request.for_role(role).answer is None


def test_implementation_reviewer_inbox_carries_the_diff_and_the_authoritative_prompt(
    tmp_path: Path,
) -> None:
    diff = "diff --git a/src/demo/factory_report.py b/src/demo/factory_report.py"
    inbox = dossier.write_inbox(tmp_path, "implementation_reviewer", 3, _request(tmp_path, diff=diff))
    body = inbox.read_text(encoding="utf-8")

    assert "## The run's diff" in body
    assert diff in body
    assert "authoritative" in body
    # No task, gate report, or delegate conversation crosses in.
    assert "Read these files first" not in body
    assert "## Check report" not in body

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
    """A correction is factory voice, never the human's (ADR 0032).

    The original round's input follows the correction, and a human note
    riding the answer keeps its own section beside it.
    """
    inbox = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        2,
        _request(
            tmp_path,
            correction="goal: is missing",
            answer="A note from the human",
        ),
    )
    body = inbox.read_text(encoding="utf-8")
    assert "## Correction" in body
    assert "goal: is missing" in body
    assert "## The human's reply" in body
    assert "A note from the human" in body
    assert "## Task" in body
    assert body.index("## Correction") < body.index("## The human's reply")
