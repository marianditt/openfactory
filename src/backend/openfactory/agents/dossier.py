"""The run dossier: every round's information exchange, as files.

A run's whole communication with its agents lives under
``.openfactory/run/`` inside the workspace (ADR 0033). The prompt that
rides argv is constant boilerplate — round number, one inbox path, the
result-protocol reminder — so no payload can ever hit the exec argument
limit again. Everything else is files:

- ``prompt.md`` — the original prompt behind the run, readable by every
  role (context; a delegate's instruction is always its brief).
- ``<role>/view.md`` — the role's repository listing, recomputed from the
  live workspace before every round, projected exactly like the role's
  view: full for the read-only roles, minus every declared test path for
  the implementer, the declared test paths alone for the tester.
- ``<role>/memory.md`` — the role's own working state. Per run, strictly
  role-private, and fully replaced by the agent every round: keep what
  matters, drop what doesn't, correct what was wrong. It is the only
  file an agent may write. Each round's outbox archives the post-round
  snapshot, so a destructive rewrite is recoverable from the frames.
- ``<role>/frames/<NNNN>-inbox.md`` — the round's whole input, written by
  the factory before the send: the caller's payload (task, brief, gate
  results, rebase conflict, review sections, delegate report-back, diff),
  the human's reply, or a protocol correction. The round number in the
  filename is the only ordering mark; frames are immutable once written.
- ``<role>/frames/<NNNN>-outbox.md`` — what the agent sent that round,
  written by the factory after the send from the parsed result: the
  canonical result line, the delivery target, the memory snapshot, and —
  appended by the graph where it derives them — the round's changed
  files. An agent never writes its own outbox.
- ``orchestrator/gates/`` — every gate round's results: the complete output
  of each step, one file each (``gate_reports``). Inboxes name these files
  and never repeat their content.
- ``orchestrator/peers/`` — the tester's and the implementer's own
  skills, verbatim, for the hub to read before relaying to them. The
  implementation reviewer is deliberately absent: how it judges is a black box in both
  directions.

Privacy is structural: the dossier stays in the run's workspace, which no
agent ever mounts. A send copies the shared prompt and the acting role's own
directory into that role's view (``publish_round``) and takes nothing but the
memory file back (``collect_memory``), so a foreign role's frames, view, and
memory do not exist inside the container. ``.openfactory/`` is a factory path in
every existing sense — excluded from derived changes and view checks,
and kept out of the run's commits by the repository exclude file.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from ..gate_reports import describe_round, list_rounds, load_round
from ..layout import parse_layout
from ..models import CheckSpec, GateRound
from ..paths import DOSSIER_DIR
from ..plan_issues import issue_body
from ..views import repo_listing, role_view, tester_listing
from .base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResult,
    AgentRole,
    AgentSend,
    DelegateQuestion,
)
from .skills import AGENT_SKILLS

SKILL_FILE = ".openfactory/skill.md"

# The delegates whose contracts the orchestrator relays to. The implementation reviewer
# is deliberately not among them: its judgment is a black box on purpose,
# and nothing about how it judges crosses out to the hub.
PEER_SKILLS = ("tester", "implementer")

PEERS_README = """\
# Your delegates' contracts

These are the tester's and the implementer's own contracts, verbatim.
They are written in each agent's own voice — read them as references:
what that agent can and cannot do, and what a brief it can act on
contains. Before you relay to a role, read its contract and write a
brief that respects it. Your delegates cannot run commands, linters,
type checkers, or test suites, and never see a report: tell them what
they need to know from it.
"""

MEMORY_SEED = """\
# Memory — {role}

(Replace this file's whole content each round — keep what matters, drop
what doesn't, correct what was wrong. Keep it short: it is working
state, not a transcript. Date entries that depend on when you learned
them, like `R3:`. When this file disagrees with the current round's
inbox or your view, the current round wins. If it is ever lost or
wrong, your previous outbox carries the last snapshot — rebuild from
it.)

## Goal

## Plan

## State

## History

## Lessons
"""


# ── paths ──────────────────────────────────────────────────────────────────


def agent_dir(workspace: Path, role: str) -> Path:
    """One role's dossier directory: view, memory, and frames."""
    return workspace / DOSSIER_DIR / str(role)


def frames_dir(workspace: Path, role: str) -> Path:
    return agent_dir(workspace, role) / "frames"


def inbox_relpath(role: str, round_no: int) -> str:
    """The workspace-relative inbox path the round prompt names."""
    return f"{DOSSIER_DIR}/{role}/frames/{round_no:04d}-inbox.md"


def _inbox_path(workspace: Path, role: str, round_no: int) -> Path:
    return frames_dir(workspace, role) / f"{round_no:04d}-inbox.md"


def _outbox_path(workspace: Path, role: str, round_no: int) -> Path:
    return frames_dir(workspace, role) / f"{round_no:04d}-outbox.md"


def memory_relpath(role: str) -> str:
    """The one dossier file the role writes, relative to the workspace."""
    return f"{DOSSIER_DIR}/{role}/memory.md"


def next_round(workspace: Path, role: str) -> int:
    """The role's next round number: one past its highest inbox file.

    The frames directory is the single source of truth — every send of
    the role writes exactly one inbox, correction and clarification
    rounds included, so counting them needs no graph bookkeeping and can
    never collide.
    """
    frames = frames_dir(workspace, role)
    if not frames.is_dir():
        return 1
    rounds = [
        int(path.name.split("-", 1)[0])
        for path in frames.glob("*-inbox.md")
        if path.name.split("-", 1)[0].isdigit()
    ]
    return (max(rounds) + 1) if rounds else 1


# ── per-send dossier writing ───────────────────────────────────────────────


def prepare_round(
    workspace: Path, agent: str, request: AgentSend, *, newcomer: bool = False
) -> int:
    """Write this round's dossier files; return the round number used.

    Called by the runner before every send, with the role-scoped input
    (`AgentSend.for_role` already applied): the prompt, the recomputed
    view, the seeded memory, the orchestrator's peer contracts, and the
    round's inbox. Only the acting role's directory is written. A `newcomer`
    starts a conversation: after another model took over, the inbox tells it
    where the role's earlier work is recorded.
    """
    round_no = next_round(workspace, agent)
    write_prompt_md(workspace, request.task)
    write_view_md(workspace, agent, request.checks)
    seed_memory(workspace, agent)
    if agent == AgentRole.ORCHESTRATOR:
        write_peers(workspace)
    write_inbox(workspace, agent, round_no, request, newcomer=newcomer and round_no > 1)
    return round_no


def publish_round(workspace: Path, role: str, view: Path) -> None:
    """Copy the skill, the shared prompt, and the role's dossier into its view."""
    source, target = workspace / DOSSIER_DIR, view / DOSSIER_DIR
    target.mkdir(parents=True)
    (view / SKILL_FILE).write_text(AGENT_SKILLS[AgentRole(role)], encoding="utf-8")
    shutil.copy2(source / "prompt.md", target / "prompt.md")
    shutil.copytree(source / str(role), target / str(role))


def collect_memory(workspace: Path, role: str, view: Path) -> None:
    """Take the round's memory file back: the one dossier file agents write."""
    written = agent_dir(view, role) / "memory.md"
    if written.is_file() and not written.is_symlink():
        shutil.copyfile(written, agent_dir(workspace, role) / "memory.md")


def write_prompt_md(workspace: Path, task: str) -> None:
    """The original prompt behind the run — every role's context."""
    target = workspace / DOSSIER_DIR / "prompt.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"# The prompt for this run\n\n{task.strip()}\n", encoding="utf-8")


def view_listing(workspace: Path, role: str, checks: list[CheckSpec]) -> str:
    """The role's repository listing, recomputed from the live workspace.

    The projection matches the role's view exactly: full for the
    read-only roles, blind to every declared test path for the
    implementer, the declared test paths alone for the tester. The
    layout re-read is parse-only: ``prepare`` validated the tree, and this
    happens mid-run while the run changes it. The commands that judge the
    change follow, for the roles that may know them.
    """
    if role == AgentRole.TESTER:
        body = tester_listing(workspace, parse_layout(workspace))
    elif role == AgentRole.IMPLEMENTER:
        hidden = role_view(AgentRole.IMPLEMENTER, parse_layout(workspace)).deny
        body = repo_listing(workspace, hidden)
    else:
        body = repo_listing(workspace)
    if checks:
        body += "\n\nChecks the change has to pass:\n" + "\n".join(
            f"- {check.name} (in `{check.directory}`): `{check.command}`" for check in checks
        )
    return body


def write_view_md(workspace: Path, role: str, checks: list[CheckSpec]) -> None:
    """Write the role's listing into its dossier directory."""
    body = view_listing(workspace, role, checks)
    target = agent_dir(workspace, role) / "view.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"# Your view — {role}\n\n{body}\n", encoding="utf-8")


def seed_memory(workspace: Path, role: str) -> None:
    """Create the role's memory file on its first round, with the skeleton."""
    target = agent_dir(workspace, role) / "memory.md"
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(MEMORY_SEED.format(role=role), encoding="utf-8")


def write_peers(workspace: Path) -> None:
    """The orchestrator's peer contracts: the delegates' own skills."""
    peers = agent_dir(workspace, AgentRole.ORCHESTRATOR) / "peers"
    peers.mkdir(parents=True, exist_ok=True)
    (peers / "README.md").write_text(PEERS_README, encoding="utf-8")
    for role in PEER_SKILLS:
        (peers / f"{role}.md").write_text(AGENT_SKILLS[AgentRole(role)], encoding="utf-8")


# ── inbox rendering ────────────────────────────────────────────────────────


def _section(title: str, body: str) -> str:
    return f"## {title}\n\n{body.strip()}\n"


def _quote(text: str) -> str:
    """Someone's words as a blockquote, so no heading in them opens a section."""
    return "\n".join(f"> {line}".rstrip() for line in text.strip().splitlines())


def _delegate_result_section(result) -> str:
    files = (
        "\n".join(f"- {path}" for path in result.changed_files)
        or "- (none derived)"
    )
    return _section(
        "The previous delegate round",
        f"Role: {result.role}\nSummary: {result.summary.strip()}\n"
        f"Changed files:\n{files}",
    )


def _question_section(asked: DelegateQuestion) -> str:
    changed = "\n".join(f"- {path}" for path in asked.changed_files) or "- (none)"
    return _section(
        f"The {asked.role}'s open question",
        f"{_quote(asked.question)}\n\n"
        f"Files it changed before asking:\n{changed}\n\n"
        f"Look the answer up in the repository and send the {asked.role} a complete "
        "brief that contains it. Ask the human only when the repository and the "
        "prompt cannot settle it. The question stays open, and committing is not "
        f"available, until the {asked.role} has its next brief.",
    )


def _conflict_section(report) -> str:
    paths = "\n".join(f"- {path}" for path in report.conflicts) or "- (none reported)"
    output = report.output.strip() or "The rebase reported no further diagnostics."
    return _section(
        "Rebase conflict",
        f"Base branch: {report.base_branch or 'the configured base branch'}\n"
        f"Base sha: {report.base_sha or 'unknown'}\n"
        f"Workspace head: {report.head_sha or 'unknown'}\n"
        f"Conflicted paths:\n{paths}\n\n{output}",
    )


_QUALITY_FRAMING = (
    "From: the quality gate. It found the problems below in the rebased "
    "commit. Brief the tester from the file of the test files alone and "
    "the implementer from the file of the source files alone, as "
    "'Quality findings' in your contract says. When both have findings, "
    "delegate to both in sequence."
)
_CONFLICT_FRAMING = (
    "From: the rebase. The rebase onto the latest base stopped with "
    "conflicts. Decide which delegate — the tester, the implementer, "
    "or both — resolves them, and write the brief for the delegate "
    "you choose now. Ask the human only when the delegation is "
    "unclear. Committing is not available until the conflicts are "
    "resolved and the rebase has continued."
)
_CHECKS_FRAMING = (
    "From: the {gate} gate. The {subject} failed on the rebased "
    "commit. Decide which delegate should fix the failure and write "
    "its brief. Relay only what the chosen delegate needs. Give the "
    "tester interfaces, never the source behind them, and describe a "
    "failing test to the implementer only as behavior: expected and actual."
)
_REJECTION_FRAMING = (
    "From: the implementation reviewer's verdict: the change was rejected. "
    "Decide which delegate — the tester, the implementer, or both in "
    "sequence — should address it, and write the brief for the "
    "delegate you choose now. Relay only what the chosen delegate "
    "needs, and tell the implementer nothing about the tests."
)
_START_FRAMING = (
    "From: the run's start. Route the engineering task below: "
    "delegate to the tester or the implementer with a brief, or — "
    "once their work is complete — commit it. This continues your "
    "session: earlier questions and answers are already in it, and "
    "your view reflects every change made so far."
)


def _latest_gate_section(workspace: Path) -> list[str]:
    """The failed gate round the current work is about, for every round after its own."""
    latest = list_rounds(workspace)[-1:]
    return [
        _section("The latest gate round", describe_round(gate))
        for gate in latest
        if not gate.passed
    ]


def _gate_frame(gate: GateRound) -> tuple[str, list[str]]:
    """The framing and the files of a failed gate round."""
    if gate.gate == "quality":
        return _QUALITY_FRAMING, [_section("Quality report", describe_round(gate))]
    subject = "tests" if gate.gate == "tests" else "static checks"
    framing = _CHECKS_FRAMING.format(gate=gate.gate, subject=subject)
    return framing, [_section("Check report", describe_round(gate))]


def _orchestrator_frame(request: AgentSend) -> tuple[str, list[str]]:
    """The orchestrator's framing line and payload sections, by round type."""
    if request.check_report:
        framing, sections = _gate_frame(load_round(request.workspace, request.check_report))
    elif request.conflict_report:
        framing = _CONFLICT_FRAMING
        sections = [_conflict_section(request.conflict_report)]
    elif request.review_feedback:
        framing = _REJECTION_FRAMING
        sections = [_section("Review feedback", request.review_feedback)]
    else:
        framing = _START_FRAMING
        sections = [_section("Task", request.task)]
    if request.delegate_result is not None:
        sections.append(_delegate_result_section(request.delegate_result))
    if request.open_question is not None:
        sections.append(_question_section(request.open_question))
    if not request.check_report:
        sections += _latest_gate_section(request.workspace)
    return framing, sections


def _delegate_frame(request: AgentSend) -> tuple[str, list[str]]:
    framing = (
        "From: the orchestrator — a relayed brief. The brief below is your "
        "whole round-specific instruction; the run's prompt is the context "
        "around it, never a substitute for it."
    )
    sections = [_section("The brief", request.brief or "")]
    return framing, sections


def _implementation_reviewer_frame(request: AgentSend) -> tuple[str, list[str]]:
    framing = (
        "From: the factory. The change as it sits — judge it against the "
        "run's prompt as the human's answers below amend it. Both are "
        "authoritative, and an answer outranks the prompt. No brief or gate "
        "report accompanies this round."
    )
    answers = "\n\n".join(
        f"### {number}. Asked by the {item.asker}\n\n"
        f"{_quote(item.question)}\n\nThe human answered:\n\n{_quote(item.answer)}"
        for number, item in enumerate(request.human_answers, start=1)
    )
    diff = (request.diff or "").strip() or "(the run changed nothing)"
    sections = [
        _section(
            "What the human answered in this run",
            answers or "(nobody has asked the human anything yet)",
        ),
        _section("The run's diff", diff),
    ]
    return framing, sections


def _planner_frame(request: AgentSend) -> tuple[str, list[str]]:
    if request.review_feedback:
        framing = (
            "From: the plan reviewer's verdict. Your proposal was rejected and "
            "the human has not seen it. Interview again: ask the human what "
            "only they can answer, and propose a revised plan once the "
            "feedback is resolved."
        )
        return framing, [
            _section("The idea", request.task),
            _section("Plan reviewer feedback", request.review_feedback),
        ]
    if request.answer:
        framing = (
            "From: the human's reply to your last question. Continue the "
            "interview, or propose the plan when nothing material is "
            "missing. Earlier questions and answers are already in your "
            "session."
        )
    else:
        framing = (
            "From: the run's start. Refine the feature idea below into a "
            "plan of issues. This begins your interview: ask where a plan "
            "would otherwise rest on an implicit assumption."
        )
    sections = [_section("The idea", request.task)]
    return framing, sections


def _plan_reviewer_frame(request: AgentSend) -> tuple[str, list[str]]:
    framing = (
        "From: the factory. Judge the proposed plan against the readiness "
        "criteria of your contract. The issues below are shown exactly as "
        "they would be filed."
    )
    sections = [_section("The idea", request.task)]
    if request.interview:
        sections.append(_section("What the human said", "\n\n".join(request.interview)))
    proposal = request.proposal
    if proposal is not None:
        for step, item in enumerate(proposal.items, start=1):
            sections.append(
                _section(
                    f"Proposed issue {step}: {item.title.strip()}",
                    f"~~~~~~markdown\n{issue_body(proposal, step, item)}\n~~~~~~",
                )
            )
    return framing, sections


def write_inbox(
    workspace: Path, role: str, round_no: int, request: AgentSend, *, newcomer: bool = False
) -> Path:
    """Render this round's inbox: the whole input, as one markdown file."""
    if role == AgentRole.ORCHESTRATOR:
        framing, sections = _orchestrator_frame(request)
    elif role == AgentRole.IMPLEMENTATION_REVIEWER:
        framing, sections = _implementation_reviewer_frame(request)
    elif role == AgentRole.PLANNER:
        framing, sections = _planner_frame(request)
    elif role == AgentRole.PLAN_REVIEWER:
        framing, sections = _plan_reviewer_frame(request)
    else:
        framing, sections = _delegate_frame(request)

    parts: list[str] = []
    if newcomer:
        parts.append(
            _section(
                "You are taking over",
                "Another agent held your role in this run until now, and you do not have its "
                f"conversation. Read `{memory_relpath(role)}` and the earlier frames in "
                f"`{DOSSIER_DIR}/{role}/frames/` first; they are your history.",
            )
        )
    if request.unfinished:
        parts.append(
            _section(
                "Unfinished work",
                "An earlier attempt at this round was interrupted after it changed these files. "
                "Review them, keep what is right, and finish the round:\n\n"
                + "\n".join(f"- `{path}`" for path in request.unfinished),
            )
        )
    if request.correction:
        # A factory correction, never the human's voice (ADR 0032): the
        # original round's input follows so the role can answer again in
        # the same session with the full context intact.
        framing = (
            "From: the factory — your previous final answer was not "
            "accepted; the original round's input follows below."
        )
        parts.append(_section("Protocol correction", request.correction))
    parts.extend(sections)
    if request.answer:
        parts.append(_section("The human's reply", request.answer))

    target = _inbox_path(workspace, role, round_no)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"# Inbox — round {round_no} — {role}\n\n{framing}\n\n" + "\n".join(parts),
        encoding="utf-8",
    )
    return target


def frame_prompt(role: str, round_no: int) -> str:
    """The constant argv prompt: who acts, on which files, and how it ends."""
    return (
        f"You are the OpenFactory {AgentRole(role).label}. "
        f"`{SKILL_FILE}` is your contract for every round: "
        "read it before your first action, and again whenever you no longer have it in full. "
        f"Round {round_no}: read {inbox_relpath(role, round_no)} and act on it. "
        "Make the OPENFACTORY_RESULT line your entire final message."
    )


# ── outbox writing ─────────────────────────────────────────────────────────


def _result_line(result: AgentResult) -> str:
    """The round's decision as the canonical result line, for the archive."""
    if isinstance(result, AgentQuestion):
        payload = {"status": "question", "question": result.question}
    elif isinstance(result, AgentFailure):
        payload = {"status": result.status, "error": result.error}
    else:
        assert isinstance(result, AgentDone)
        data = result.payload.model_dump(mode="json", exclude_none=True)
        data.pop("agent", None)
        data["status"] = "done"
        payload = data
    return "OPENFACTORY_RESULT: " + json.dumps(payload, ensure_ascii=False)


def _delivery_target(role: str, result: AgentResult) -> str:
    if isinstance(result, AgentFailure):
        return "the factory — the round failed"
    if isinstance(result, AgentQuestion) and role not in _DELEGATES:
        return "the human — the factory relays the question"
    if role == AgentRole.ORCHESTRATOR:
        return _routed_target(result.payload.delegate)
    if role in _VERDICT_TARGETS:
        approved, rejected = _VERDICT_TARGETS[role]
        return approved if result.payload.approved else rejected
    if role == AgentRole.PLANNER:
        return "the plan reviewer — the next round's inbox"
    return "the orchestrator — the next round's inbox"


# Everything these send, a question included, goes to the orchestrator.
_DELEGATES = (AgentRole.TESTER, AgentRole.IMPLEMENTER)

# Where a reviewer's verdict goes: when it approves, and when it rejects.
_VERDICT_TARGETS = {
    AgentRole.IMPLEMENTATION_REVIEWER: (
        "the factory — publication",
        "the orchestrator — the next round's inbox",
    ),
    AgentRole.PLAN_REVIEWER: (
        "the factory — the human's confirmation",
        "the planner — the next round's inbox",
    ),
}


def _routed_target(decision) -> str:
    if decision is None:
        return "the factory — the decision was incomplete"
    if decision.role == "commit":
        return "the factory — commit, rebase, gates, and review"
    return f"the {decision.role} — the next round's inbox"


def write_outbox(
    workspace: Path, role: str, round_no: int, result: AgentResult
) -> Path:
    """Archive what the agent sent: result, target, and memory snapshot."""
    memory = agent_dir(workspace, role) / "memory.md"
    snapshot = memory.read_text(encoding="utf-8") if memory.is_file() else "(no memory file)"
    target = _outbox_path(workspace, role, round_no)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"# Outbox — round {round_no} — {role}\n\n"
        f"{_section('Result', _result_line(result))}"
        f"{_section('Delivered to', _delivery_target(role, result))}"
        f"{_section('Memory after this round', snapshot)}",
        encoding="utf-8",
    )
    return target


def append_outbox_facts(workspace: Path, role: str, title: str, items: list[str]) -> None:
    """Append factory-derived facts to the role's most recent outbox.

    The graph calls this where it derives what the agent never reports —
    the round's changed paths — so the outbox becomes the complete record
    of the round: what was sent, what it actually changed, and the
    memory it left behind.
    """
    frames = frames_dir(workspace, role)
    outboxes = sorted(frames.glob("*-outbox.md")) if frames.is_dir() else []
    if not outboxes:
        return
    body = "\n".join(f"- {item}" for item in items) or "- (none)"
    with outboxes[-1].open("a", encoding="utf-8") as handle:
        handle.write(f"\n## {title}\n\n{body}\n")
