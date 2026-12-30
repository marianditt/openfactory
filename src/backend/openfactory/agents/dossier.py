"""The run dossier: every round's input, as files.

Everything an agent reads about its round lies under ``.openfactory/run/`` in
its view (ADR 0033, ADR 0049). The prompt that rides argv is constant: the round
number, one inbox path, and the tools that end the round. The files:

- ``<role>/view.md`` — the role's repository listing, recomputed from the
  live workspace before every round, projected exactly like the role's
  view: full for the read-only roles, minus every declared test path for
  the implementer, the declared test paths alone for the tester.
- ``<role>/memory.md`` — the role's own working state. Per run, strictly
  role-private, and fully replaced by the agent every round. It is the only
  file an agent may write.
- ``<role>/steps/`` — the files the role handed in and was given in this run,
  unchanged, and its memory after each step. They are copied from the run's
  step folders (`steps`) and exist in the view alone. The human's order is
  among them in every view.
- ``<role>/frames/<NNNN>-inbox.md`` — what a round is about, written by the
  factory before the send: which files it works on, and what no message
  carries, such as a correction. Frames are immutable once written.
- ``orchestrator/peers/`` — the tester's and the implementer's own
  skills, verbatim, for the hub to read before relaying to them. The
  implementation reviewer is deliberately absent: how it judges is a black box in both
  directions.

Privacy is structural: the dossier stays in the run's workspace, which no
agent ever mounts. A send copies the acting role's own files into that role's view (``publish_round``) and takes nothing but the
memory file back (``collect_memory``), so a foreign role's messages, view, and
memory do not exist inside the container. ``.openfactory/`` is a factory path in
every existing sense — excluded from derived changes and view checks,
and kept out of the run's commits by the repository exclude file.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from ..layout import parse_layout
from ..mentions import mentioned
from ..messages import Answer, Message, Plan, Question, Task
from ..models import AgentRole, CheckSpec
from ..paths import DOSSIER_DIR
from ..plan_issues import issue_body
from ..views import repo_listing, role_view, tester_listing
from .base import AgentSend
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
what that agent can and cannot do, and what a task it can act on
contains. Before you send one to a role, read its contract and respect
it. Your delegates cannot run commands, linters,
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
wrong, `steps/` has it as each of your earlier steps left it.)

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


def memory_relpath(role: str) -> str:
    """The one dossier file the role writes, relative to the workspace."""
    return f"{DOSSIER_DIR}/{role}/memory.md"


def step_relpath(role: str, file: str) -> str:
    """Where a role finds one file of the run's step folders in its view."""
    return f"{DOSSIER_DIR}/{role}/steps/{file}"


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
    (`AgentSend.for_role` already applied): the recomputed view, the seeded memory, the orchestrator's peer contracts, and the
    round's inbox. Only the acting role's directory is written. A `newcomer`
    starts a conversation: after another model took over, the inbox tells it
    where the role's earlier work is recorded.
    """
    round_no = next_round(workspace, agent)
    write_view_md(workspace, agent, request.checks)
    seed_memory(workspace, agent)
    if agent == AgentRole.ORCHESTRATOR:
        write_peers(workspace)
    write_inbox(workspace, agent, round_no, request, newcomer=newcomer and round_no > 1)
    return round_no


def publish_round(workspace: Path, role: str, view: Path, history: dict[str, Path]) -> None:
    """Copy what the role reads into its view.

    That is the skill, its dossier, and its `history`: the files of its steps so
    far (`StepFolders.seen_by`).
    """
    source, target = workspace / DOSSIER_DIR, view / DOSSIER_DIR
    target.mkdir(parents=True)
    (view / SKILL_FILE).write_text(AGENT_SKILLS[AgentRole(role)], encoding="utf-8")
    shutil.copytree(source / str(role), target / str(role))
    for name, file in history.items():
        copy = view / step_relpath(role, name)
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, copy)


def collect_memory(workspace: Path, role: str, view: Path) -> str:
    """Take the round's memory file back: the one dossier file agents write."""
    written = agent_dir(view, role) / "memory.md"
    kept = agent_dir(workspace, role) / "memory.md"
    if written.is_file() and not written.is_symlink():
        shutil.copyfile(written, kept)
    return kept.read_text(encoding="utf-8", errors="replace")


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


def _received_section(role: str, request: AgentSend) -> list[str]:
    """The files this round works on, never their content."""
    lines = [
        f"- `{step_relpath(role, file)}`: {_named(message, role)}"
        for file, message in request.received.items()
    ]
    if request.diff:
        lines.append(f"- `{step_relpath(role, request.diff)}`: the change to judge")
    return [_section("Read these files first", "\n".join(lines))]


def _named(message: Message, role: str) -> str:
    if isinstance(message, Task):
        return "what the human wants from this run" if message.from_ == "human" else "your task"
    if isinstance(message, Answer):
        to_you = ", which speaks to you" if role in mentioned(message) else ""
        return f"the human's answer to step {message.question_step}{to_you}"
    if message.from_ == "factory":
        return _named_step(message)
    sender = "your own" if message.from_ == role else f"the {AgentRole(message.from_).label}'s"
    return f"{sender} {message.type}"


def _named_step(message: Message) -> str:
    """What the factory found itself, or asked the human."""
    if isinstance(message, Question):
        return "what the factory asked the human"
    beside = " The files that its commands name lie beside it." if message.commands else ""
    return f"the factory's result of step {message.step}.{beside}"


def _question_section(asker: str, changed_files: list[str]) -> str:
    changed = "\n".join(f"- {path}" for path in changed_files) or "- (none)"
    return _section(
        f"The {asker}'s open question",
        f"Files it changed before asking:\n{changed}\n\n"
        f"Look the answer up in the repository and send the {asker} a complete "
        "task that contains it. Ask the human only when the repository and the "
        "prompt cannot settle it. The question stays open, and committing is not "
        f"available, until the {asker} has its next task.",
    )


def _words_section(role: str, agent: str, files: list[str]) -> str:
    listed = "\n".join(f"- `{step_relpath(role, file)}`" for file in files)
    return _section(
        f"The human's words for the {agent}",
        f"{listed}\n\nThe human speaks to the {agent} there. Pass on what it says in the "
        f"{agent}'s next task, without what the {agent} must not learn. Committing is not "
        f"available until the {agent} has that task.",
    )


_QUALITY_FRAMING = (
    "From: the quality gate. Its result lists the problems it found in the "
    "rebased commit. Draw the tester's task from the problems in test files alone "
    "and the implementer's from those in source files alone, as "
    "'Quality findings' in your contract says. When both have problems, "
    "delegate to both in sequence."
)
_CONFLICT_FRAMING = (
    "From: the rebase. The rebase onto the latest base stopped with "
    "conflicts, as the factory's result says. Decide which delegate — the tester, the implementer, "
    "or both — resolves them, and send its task to the delegate "
    "you choose now. Ask the human only when the delegation is "
    "unclear. Committing is not available until the conflicts are "
    "resolved and the rebase has continued."
)
_CHECKS_FRAMING = (
    "From: the checks and tests. A command failed on the rebased "
    "commit, as the factory's result says. Decide which delegate should fix the failure and send "
    "its task. Relay only what the chosen delegate needs. Give the "
    "tester interfaces, never the source behind them, and describe a "
    "failing test to the implementer only as behavior: expected and actual."
)
_REJECTION_FRAMING = (
    "From: the implementation reviewer's verdict: the change was rejected, as its result says. "
    "Decide which delegate — the tester, the implementer, or both in "
    "sequence — should address it, and send its task to the "
    "delegate you choose now. Relay only what the chosen delegate "
    "needs, and tell the implementer nothing about the tests."
)
_START_FRAMING = (
    "From: the factory. Route what the human wants: "
    "delegate to the tester or the implementer with a task, or — "
    "once their work is complete — commit it. This continues your "
    "session: earlier questions and answers are already in it, and "
    "your view reflects every change made so far."
)


_VIOLATION_FRAMING = (
    "From: the factory. A delegate changed files outside its view, also in its second "
    "attempt, as the result says. Those changes were not kept; its other changes were. Send it a "
    "task it can do inside its view, or give that part to the other delegate."
)


def _orchestrator_framing(request: AgentSend) -> str:
    """What the round is about: a conflict before anything else, then the newest result."""
    result = request.newest_result
    if result is None:
        return _START_FRAMING
    if result.from_ == AgentRole.IMPLEMENTATION_REVIEWER:
        return _REJECTION_FRAMING
    if result.from_ != "factory":
        return _START_FRAMING
    kinds = {problem.kind for problem in result.problems}
    if "violation" in kinds:
        return _VIOLATION_FRAMING
    if "quality" in kinds:
        return _QUALITY_FRAMING
    stopped = "conflict" in kinds or any(item.name == "rebase" for item in result.commands)
    return _CONFLICT_FRAMING if stopped else _CHECKS_FRAMING


def _orchestrator_frame(request: AgentSend) -> tuple[str, list[str]]:
    asked = request.open_question
    sections = [_question_section(asked.from_, request.changed_before_asking)] if asked else []
    sections += [
        _words_section(AgentRole.ORCHESTRATOR, role.label, files)
        for role, files in request.to_pass_on.items()
    ]
    return _orchestrator_framing(request), sections


def _delegate_frame() -> tuple[str, list[str]]:
    framing = (
        "From: the orchestrator. The task it sent you is your whole "
        "round-specific instruction; the run's prompt is the context "
        "around it, never a substitute for it."
    )
    return framing, []


def _implementation_reviewer_frame(request: AgentSend) -> tuple[str, list[str]]:
    change = "The change as it sits" if request.diff else "The run changed nothing"
    framing = (
        f"From: the factory. {change} — judge it against what the "
        "human wants, as the human's answers amend it. Both are "
        "authoritative, and an answer outranks the order. No task or gate "
        "result accompanies this round."
    )
    return framing, []


def _planner_frame(request: AgentSend) -> tuple[str, list[str]]:
    if request.result_from(AgentRole.PLAN_REVIEWER):
        return (
            "From: the plan reviewer's verdict. Your plan was rejected and "
            "the human has not seen it. Interview again: ask the human what "
            "only they can answer, and propose a revised plan once the "
            "feedback is resolved."
        ), []
    if any(isinstance(message, Answer) for message in request.received.values()):
        return (
            "From: the human's reply. Continue the "
            "interview, or propose the plan when nothing material is "
            "missing. Earlier questions and answers are already in your "
            "session."
        ), []
    return (
        "From: the run's start. Refine the human's feature idea into a "
        "plan of issues. This begins your interview: ask where a plan "
        "would otherwise rest on an implicit assumption."
    ), []


def _plan_reviewer_frame(request: AgentSend) -> tuple[str, list[str]]:
    framing = (
        "From: the factory. Judge the proposed plan against the readiness "
        "criteria of your contract and what the human said. The issues below are "
        "shown exactly as they would be filed."
    )
    plan = request.message_from(AgentRole.PLANNER)
    if not isinstance(plan, Plan):
        return framing, []
    return framing, [
        _section(
            f"Proposed issue {index + 1}: {task.goal}",
            f"~~~~~~markdown\n{issue_body(plan, index)}\n~~~~~~",
        )
        for index, task in enumerate(plan.tasks)
    ]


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
        framing, sections = _delegate_frame()

    parts: list[str] = []
    if newcomer:
        parts.append(
            _section(
                "You are taking over",
                "Another agent held your role in this run until now, and you do not have its "
                f"conversation. Read `{memory_relpath(role)}`, the files in "
                f"`{DOSSIER_DIR}/{role}/steps/`, and the earlier frames in "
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
            "From: the factory — your previous attempt was not "
            "accepted; the original round's input follows below."
        )
        parts.append(_section("Correction", request.correction))
    parts.extend(_received_section(role, request))
    parts.extend(sections)

    target = _inbox_path(workspace, role, round_no)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"# Inbox — round {round_no} — {role}\n\n{framing}\n\n" + "\n".join(parts),
        encoding="utf-8",
    )
    return target


def frame_prompt(role: str, round_no: int, tools: list[str]) -> str:
    """The constant argv prompt: who acts, on which files, and how it ends.

    `tools` are the exact names of the tools that hand in a message.
    """
    return (
        f"You are the OpenFactory {AgentRole(role).label}. "
        f"`{SKILL_FILE}` is your contract for every round: "
        "read it before your first action, and again whenever you no longer have it in full. "
        f"Round {round_no}: read {inbox_relpath(role, round_no)} and act on it. "
        f"End the round by calling one of these tools: {', '.join(tools)}. "
        "Nobody reads what you only write as an answer."
    )
