"""The run graph.

    prepare → draft → tester → code → commit → rebase → checks → tests → agent_review → publish → pr_review → merge → done

A run begins one of three ways: a typed prompt, a verification-only resume
of a run cancelled at escalation (ADR 0024), or a selected GitHub issue. In
the last case `prepare` pulls the issue's content with the backend-owned
token — the agent has no GitHub access — and that content, not the short
task label, is the agent prompt; the published PR statically carries
`Closes #<n>` so the merge closes the issue. That closing link is workflow
behavior the agent cannot decide away.

`draft` runs the read-only drafter first: it turns the task or issue text
into a validated implementation plan — the interfaces, acceptance criteria,
steps, known bugs, and optional guidance-only pseudo code the relay builds
on — or asks the human one question at a time through `clarify`. A
clarification answer returns to the asking role's own session, never to
another agent as a fresh prompt, and the validated plan rides the
checkpointed state into the implementer's prompt; the drafter's Q&A never
crosses roles with it. An unshaped plan fails the run loudly: the result
protocol is a contract, and a plan that drops a step silently is worse than
a run that stops.

`tester` runs next, from the plan alone: it writes the tests that would
falsify a buggy implementation of the drafter's plan — before any
implementation exists. Its view is the layout manifest's declared test
paths and nothing else, so no source crosses into its session, and its
`changed_files` are validated against the same declared globs — a path
outside them fails the run loudly, naming the path. It may ask the human
one question at a time through the shared `clarify`, and the answer
returns to its own session. The tests it writes ride the run's single
commit like any other workspace change.

`code` may also pause through `clarify` when the implementer asks a
question; that answer goes straight back to the implementer's session.
The implementer works behind the information barrier: every test path
the workspace's layout manifest declares is outside its view — excluded
from its repository listing, denied to its tools, and never named by a
gate report, which is reduced to the failure class and the source paths
it flags before it reaches the session. The
single run commit is rebased onto the latest selected base before both QA
gates, so they judge the exact commit that will be published. A failing
gate counts as a gate failure and loops back to the drafter so the plan
can be revised before the relay re-runs (drafter → tester → implementer);
a reviewer rejection counts on the same counter, so one threshold bounds
every failure loop. Once it is reached an `escalation` interrupt —
carrying the loop's `origin` (a gate's stage label or the reviewer) and
its failure feedback, nothing like a clarify's `agent`/`return_to`
routing — lets the human continue or cancel. Continue behaves as if the
human were not in the loop: the count resets and the rejection relay
re-runs — the reviewer's own sections, or a synthesized drafter-led
relay for a gate, spent once the relay closes — then the amended commit
moves through rebase → checks → tests → `agent_review` again. A run
cancelled at that decision can later be
resumed for verification only: the runner re-enters the checkpointed
thread at `rebase` (as if `commit` had just finished) with the failure
count kept, so the gates and the reviewer re-run against a
possibly-fixed base and either publish or escalate again immediately —
never with another agent fix round. Rebase conflicts are resolved autonomously by the
same session, are bounded by `checks_attempts`, and never escalate. Every
node checks for cancellation on entry, so no separate guard phase is
needed; side effects happen before their interrupt, so resuming never
repeats a commit or a push; failure-loop relays amend the one run commit.

`agent_review` runs once both gates have passed: the read-only reviewer,
with the full repository view, judges the run's whole diff against the
task or issue that asked for it — the authoritative prompt — with the
drafter's plan along as context only, never as an excuse for a change
that misses the prompt. Its verdict is binary. A question pauses through
the shared `clarify` and the answer returns to the reviewer's own
session; asking is never a rejection. A rejection carries structured
feedback, one actionable section per relay agent (`drafter`, `tester`,
`implementer`) with the explicit `none` where an agent has nothing to
address — and an all-`none` rejection, or a verdict without its shape,
fails the run loudly instead of looping without content. The relay
re-enters only the statically selected agents, in order: an agent runs
when its own section or any earlier one is actionable, so an
implementer-only rejection re-codes alone while a plan out of line with
the prompt re-plans the whole relay. The amended single commit is
rebased and both gates re-run before the reviewer judges again, and the
feedback is spent once the relay completes at `code`. A rejection counts
as a failed round on the same counter as the gates: below the threshold
the relay re-runs at once, at it the run escalates and the human's
Continue is what re-enters it. Approval publishes;
providers that do not support pull requests stop there, with nothing to
publish, and the human PR review that follows publishing is `pr_review`.

The agent session itself lives on disk, one instance per (run, agent)
(see `agents.runtime`); the graph state carries only small handles, so
restarts, interrupts, and idle waits are harmless.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from ..agents.base import (
    DRAFTER,
    IMPLEMENTER,
    REVIEWER,
    TESTER,
    AgentHandle,
    AgentResult,
    AgentRunner,
    ConflictReport,
)
from ..checks import PRECOMMIT, PREPUSH, GateRunner, resolve_checks
from ..config import Settings
from ..connectors.github import issue_number
from ..connectors.repos import RebaseResult, RepoProvider, get_repo_provider
from ..events import EventRecorder
from ..layout import Layout, glob_matches, load_layout, parse_layout

# The escalation gate choices live in `models`: the store recognizes a run
# cancelled at escalation by them, so they are domain constants, not graph
# locals. PR review's choices stay here — only the graph and the API share
# them.
from ..models import (
    GATE_CANCEL,
    GATE_CHOICES,
    GATE_CONTINUE,
    GATE_DESTRUCTIVE,
    CheckSpec,
    EscalationOrigin,
    ImplementationPlan,
)
from ..reports import sanitize_report
from ..store import Store
from ..views import projected_paths, role_view
from .state import RunState

# Choices offered by the `pr_review` interrupt. Decisions are deterministic
# actions, so the human answers with one of these exact strings — the cockpit
# renders them as buttons and the respond API refuses anything else. The graph
# compares them by equality; free text is never parsed into an action.
PR_REVIEW_APPROVE = "Approve and merge"
PR_REVIEW_REJECT = "Reject and close"
PR_REVIEW_LEAVE_OPEN = "Leave open"
PR_REVIEW_CHOICES = [PR_REVIEW_APPROVE, PR_REVIEW_REJECT, PR_REVIEW_LEAVE_OPEN]

# Which listed choices perform a destructive action. The cockpit styles
# exactly these as danger buttons — it never guesses from the label text.
PR_REVIEW_DESTRUCTIVE = [PR_REVIEW_REJECT]

# A rejection's relay re-enters the selected agents' own nodes, in relay
# order: the same node ids a clarification answer returns each role to, so
# a relay round and its resume share one routing table.
RELAY_NODES = {DRAFTER: "draft", TESTER: "tester", IMPLEMENTER: "code"}

_REPORT_IN_EVENT = 2000


class RunCancelled(Exception):
    """Raised on node entry (or at escalation) when the user cancels a run."""


def _validate_plan(result: AgentResult) -> dict | None:
    """Keep only a shaped implementation plan; the result protocol is a contract.

    The whole plan validates at once — the steps and criteria are one
    contract, so a malformed step must not silently drop from the plan.
    An unshaped plan returns `None` and the draft node fails the run
    loudly rather than implementing against a plan with holes in it.
    """
    try:
        plan = ImplementationPlan.model_validate(result.implementation_plan or {})
    except ValidationError:
        return None
    return plan.model_dump()


def _validate_review(result: AgentResult) -> dict:
    """The rejection's feedback, all three sections present and shaped.

    Like the drafter's plan, the reviewer's rejection validates whole:
    every relay agent has a section, every section is a non-empty string,
    and the explicit `none` is how an agent with nothing to address says
    so. A rejection whose every section is `none` fails the run loudly —
    a rejection that names nothing to change is a loop without content,
    which is worse than a run that stops.
    """
    if not isinstance(result.feedback, dict):
        raise RuntimeError(
            "the reviewer rejected the change without shaped feedback; "
            "the result protocol requires feedback with a 'drafter', a "
            "'tester', and an 'implementer' section "
            f"(summary: {result.summary or result.text or 'none'})"
        )
    sections: dict[str, str] = {}
    for role in (DRAFTER, TESTER, IMPLEMENTER):
        section = result.feedback.get(role)
        if not isinstance(section, str) or not section.strip():
            raise RuntimeError(
                "the reviewer's feedback must carry a non-empty "
                f"'{role}' section — the explicit word none when that "
                "agent has nothing to address"
            )
        sections[role] = section.strip()
    if all(section.lower() == "none" for section in sections.values()):
        raise RuntimeError(
            "the reviewer's rejection is invalid: every feedback section "
            "is none. Never reject without naming what must change."
        )
    return sections


def _relay_order(sections: dict) -> list[str]:
    """The agents a rejection's relay owes a round, statically selected.

    An agent runs when its own section is actionable or any earlier
    agent's is: the implementer always closes a valid rejection (it
    re-codes against whatever moved upstream), while agents past the
    last actionable section never re-enter — their work was not what the
    reviewer rejected.
    """
    selected: list[str] = []
    actionable = False
    for role in (DRAFTER, TESTER, IMPLEMENTER):
        actionable = actionable or sections[role].lower() != "none"
        if actionable:
            selected.append(role)
    return selected


@dataclass
class GraphDeps:
    settings: Settings
    store: Store
    recorder: EventRecorder
    agent: AgentRunner
    # The read-only drafter whose plan the implementer codes against; one
    # persistent session per (run, agent), like every role.
    drafter: AgentRunner
    # The tester whose falsifying tests are written from the drafter's
    # plan, before any implementation exists; one persistent session per
    # (run, agent), like every role.
    tester: AgentRunner
    # The read-only reviewer that judges the run's diff against the
    # authoritative prompt once both gates pass, and whose structured
    # rejections re-enter the relay; one persistent session per (run,
    # agent), like every role.
    reviewer: AgentRunner
    gate: GateRunner


def _repo_context(workspace: Path, hidden: tuple[str, ...] = ()) -> str:
    """The repository listing and README shared into agent prompts.

    ``hidden`` globs remove every matching path from the listing: a role
    that must not see the tests — the implementer, whose view denies
    every declared test glob — must not learn their names here either.
    """
    readme = ""
    for name in ("README.md", "README.rst", "README.txt"):
        candidate = workspace / name
        if candidate.is_file():
            readme = candidate.read_text(encoding="utf-8", errors="replace")[:4000]
            break
    files: list[str] = []
    for path in sorted(workspace.rglob("*")):
        if ".git" in path.parts or len(files) >= 120:
            continue
        if path.is_file():
            rel = str(path.relative_to(workspace))
            if any(glob_matches(glob, rel) for glob in hidden):
                continue
            files.append(rel)
    listing = "\n".join(files)
    return f"Files:\n{listing}\n\nREADME:\n{readme}".strip()


def _tester_context(workspace: Path, layout: Layout) -> str:
    """The tester's repository listing: the declared test paths alone.

    The same declared globs that bound the tester's view bound this
    listing: every file it names is a test path the tester may touch,
    and nothing else crosses — no source, no README, not even the
    manifest that names the bounds. The scaffold directories its globs
    are anchored under are named alongside, so the tester can create
    new tests where they are declared even where none exist yet.
    """
    view = role_view(TESTER, layout)
    files = projected_paths(workspace, layout, TESTER)
    listing = "\n".join(files) or "(no test files exist yet — write the first ones)"
    parts = [f"Files:\n{listing}"]
    if view.scaffold:
        parts.append(
            "Scaffolded test directories (create new tests there):\n"
            + "\n".join(f"- {rel}" for rel in view.scaffold)
        )
    return "\n\n".join(parts)


def _pr_body(state: RunState) -> str:
    """The PR body the workflow writes — the agent never authors it.

    An issue-driven run statically closes its selected issue on merge: the
    closing reference rides in this body, so merging the PR is what closes
    the issue, and no agent choice can drop the link.
    """
    parts: list[str] = []
    if state.get("summary"):
        parts.append(str(state["summary"]))
    number = issue_number(state.get("issue"))
    if number:
        parts.append(f"Closes #{number}")
    parts.append("_Generated by OpenFactory._")
    return "\n\n".join(parts)


async def _load_repo_checks(
    store: Store, repo_ref: str | None
) -> tuple[list[CheckSpec] | None, str]:
    """Load a repo's saved checks and its optional gate setup command.

    `None` checks means there is no saved config, so the legacy settings and
    discovery fallback applies. An explicit (possibly empty) saved config wins.
    Setup is shared by both gate stages and by the rebase that precedes them.
    """
    if not repo_ref:
        return None, ""
    stored = await store.list_repo_checks(repo_ref)
    configured = await store.get_factory_setting(f"repo_checks_configured:{repo_ref}")
    if not (stored or configured == "1"):
        return None, ""
    checks = [
        CheckSpec(**{k: v for k, v in item.items() if k in ("name", "command", "stage")})
        for item in stored
    ]
    return checks, await store.get_repo_checks_setup(repo_ref)


def build_graph(deps: GraphDeps, checkpointer):
    settings = deps.settings
    store = deps.store
    recorder = deps.recorder
    agent = deps.agent
    drafter = deps.drafter
    tester = deps.tester
    reviewer = deps.reviewer
    gate = deps.gate

    async def emit(run_id: str, type: str, message: str | None = None, data: dict | None = None):
        return await recorder.emit(run_id, type, message=message, data=data or {})

    def relay_section(state: RunState, role: str) -> str | None:
        """This role's rejection section, when the relay reaches its round.

        The head of `relay_agents` names whose round this is; a role never
        entered any other way. The section rides through as the reviewer
        wrote it — including the explicit `none`, which tells the role's
        prompt that nothing is addressed to it and the change sits
        upstream — and `None` means the round is not a rejection relay
        round at all.
        """
        remaining = state.get("relay_agents") or []
        if not remaining or str(remaining[0]) != role:
            return None
        return str((state.get("review_feedback") or {}).get(role) or "none")

    def pop_relay(state: RunState, updates: RunState) -> RunState:
        """Spend this role's relay slot once its round completes.

        The head this node was entered on is gone; the routers read what
        is left to send the next statically selected agent its round.
        The implementer closes every valid rejection, so the relay's
        feedback is spent with the last slot: nothing downstream may
        re-consume it.
        """
        updates["relay_agents"] = list((state.get("relay_agents") or [])[1:])
        if not updates["relay_agents"]:
            updates["review_feedback"] = None
        return updates

    def provider_for(state: RunState) -> RepoProvider:
        return get_repo_provider(settings, state.get("repo"))

    def handle_of(state: RunState, role: str = IMPLEMENTER) -> AgentHandle:
        """The role's checkpointed handle, or a fresh one for its instance.

        The role-keyed map is the source of truth; `agent_handle` keeps the
        workflow owner's handle for checkpoints written before the map
        existed, so an in-flight upgrade resumes unchanged.
        """
        handle = AgentHandle.from_dict((state.get("agent_handles") or {}).get(role))
        if handle is None:
            handle = AgentHandle.from_dict(state.get("agent_handle"))
        return handle or AgentHandle(
            instance_id=state["run_id"], session_id="", agent=role
        )

    def handles_of(state: RunState) -> list[AgentHandle]:
        """Every agent handle the checkpoint carries, deduplicated by role."""
        found: dict[str, AgentHandle] = {}
        for role, payload in (state.get("agent_handles") or {}).items():
            handle = AgentHandle.from_dict(payload)
            if handle is not None:
                found[str(role)] = handle
        legacy = AgentHandle.from_dict(state.get("agent_handle"))
        if legacy is not None:
            found.setdefault(legacy.agent or IMPLEMENTER, legacy)
        return list(found.values())

    def guarded(name: str, fn):
        """Check cancellation on entry to every node, without a guard phase.

        The runner's watcher still covers a request arriving mid-node; this
        wrapper covers every phase boundary, including the first one, so a
        claimed run with a pending cancel never touches the workspace.
        """
        async def node(state: RunState) -> RunState:
            if await store.is_cancel_requested(state["run_id"]):
                raise RunCancelled(f"cancelled by user before {name}")
            return await fn(state)

        node.__name__ = name
        return node

    async def prepare(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Preparing workspace", {"phase": "prepare"})
        workspace = (settings.workspaces_dir / run_id).resolve()
        provider = provider_for(state)
        base_sha = await provider.prepare(workspace, state.get("repo"))
        # The layout contract: the root `apps:` registry of the workspace's
        # openfactory.yaml is the one place that decides which paths are
        # source and which are test. It is loaded and validated here —
        # before any agent sees the workspace — so a missing app or an
        # unmapped path fails the run with the app path and the offending
        # glob, never as a surprise mid-run. The plan workflow skips this
        # gate: it files issues, it never judges the tree.
        layout = load_layout(workspace)
        if layout.apps:
            await emit(
                run_id,
                "log",
                "Resolved the workspace layout: "
                + ", ".join(f"{app.name} at {app.path}" for app in layout.apps),
                {
                    "stream": "system",
                    "phase": "prepare",
                    "apps": [
                        {
                            "name": app.name,
                            "path": app.path,
                            "tests": list(app.tests),
                        }
                        for app in layout.apps
                    ],
                },
            )
        context = _repo_context(workspace)
        # The implementer never sees the tests: the same declared globs
        # that bound the tester's view hide every test path from the
        # implementer's listing, so its rounds carry the blind context.
        # The tester never sees the source: its listing is the declared
        # test paths alone. The full listing stays with the read-only
        # roles that keep the full view, and all three are frozen here —
        # one pass, one contract.
        hidden = role_view(IMPLEMENTER, layout).deny
        blind_context = _repo_context(workspace, hidden) if hidden else context
        tester_context = _tester_context(workspace, layout)
        # The issue entry point: the workflow — never the agent — pulls the
        # selected issue with the backend-owned token, and the content becomes
        # the agent prompt (see `code`). Only text crosses toward the session,
        # and a provider that cannot resolve the reference fails the run here
        # instead of silently downgrading it to the short task label.
        issue_text = None
        if state.get("issue"):
            issue_text = await provider.issue_content(state.get("repo"), state.get("issue"))
            await emit(
                run_id,
                "log",
                "Loaded the selected issue; its content is the prompt.",
                {"stream": "system", "phase": "prepare", "issue": state.get("issue")},
            )
        await store.update_run(run_id, base_sha=base_sha)
        await emit(
            run_id,
            "phase.finished",
            "Workspace ready",
            {"phase": "prepare", "base_sha": base_sha, "provider": provider.name},
        )
        return {
            "workspace": str(workspace),
            "base_sha": base_sha,
            "repo_context": context,
            "repo_context_blind": blind_context,
            "repo_context_tests": tester_context,
            "issue_text": issue_text,
        }

    async def draft(state: RunState) -> RunState:
        """One drafting round: a question, or the validated implementation plan.

        The drafter is read-only — its session drafts the plan the relay
        builds on and never writes a file. A question pauses through
        `clarify` and the human's answer returns to this same session;
        anything the drafter asked stays between it and the human. A done
        round validates the whole plan at once: an unshaped plan fails the
        run here, loudly, because a plan that silently drops a step is
        worse than a run that stops. A rejection's relay or a failed QA
        gate re-enters this same session with its drafter section — a plan
        out of line with the authoritative prompt or the failing gate is
        re-drafted against the same task — and the re-validated plan rides
        the state into the relay's downstream rounds. The gate's report is
        consumed here, so it never reaches the implementer as a fix prompt.
        """
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Drafting the plan", {"phase": "draft"})
        # A relay round reaches this node only when the reviewer's feedback
        # or a failing gate selected the drafter; the section is the round's
        # whole input, never a fresh prompt from another role.
        section = relay_section(state, DRAFTER)

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        # The session persists across rounds; the handle rides the state.
        handle = await drafter.open(run_id, emit=agent_emit)
        result = None
        for attempt in range(settings.agent_rate_limit_retries + 1):
            result = await drafter.send(
                handle,
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                check_report=None,
                review_feedback=section,
                workspace=Path(state["workspace"]),
                repo_context=state.get("repo_context") or "",
                emit=agent_emit,
                run_id=run_id,
            )
            if result.status != "rate_limited":
                break
            if attempt < settings.agent_rate_limit_retries:
                wait = settings.agent_rate_limit_backoff * (attempt + 1)
                await emit(
                    run_id,
                    "log",
                    f"Rate limited; retrying in {wait}s",
                    {"stream": "system", "phase": "draft", "retry": attempt + 1},
                )
                await asyncio.sleep(wait)
        if result is not None and result.status == "rate_limited":
            raise RuntimeError(
                result.error or "the drafter stayed rate-limited; try again later"
            )
        if result.status == "error":
            raise RuntimeError(result.error or "the drafter failed")
        if result.status == "question":
            question = result.question or result.text or "Could you clarify what you want?"
            await emit(
                run_id,
                "phase.finished",
                "Waiting for clarification",
                {"phase": "draft", "status": "question"},
            )
            return {
                "agent_handles": {
                    **(state.get("agent_handles") or {}),
                    DRAFTER: handle.to_dict(),
                },
                # The answer was consumed by this round; the session keeps
                # every earlier question and answer in context.
                "answer": None,
                "question": question,
                # Who asked: the clarify resume routes the answer back into
                # the asking role's own session.
                "question_agent": DRAFTER,
                "implementation_plan": None,
                # A gate's report was folded into the drafter's section;
                # consuming it here keeps it out of the implementer's fix
                # prompt when this relay reaches `code`.
                "check_report": None,
                "check_stage": None,
            }
        if result.status != "done":
            raise RuntimeError(f"the drafter returned an unknown status: {result.status}")

        plan = _validate_plan(result)
        if plan is None:
            raise RuntimeError(
                "the drafter returned no usable implementation plan; the "
                "result protocol requires an implementation_plan with goal, "
                "interfaces, acceptance_criteria, steps, and known_bugs "
                f"(summary: {result.summary or result.text or 'none'})"
            )
        await emit(
            run_id,
            "phase.finished",
            "Plan drafted",
            {
                "phase": "draft",
                "status": "done",
                "interfaces": len(plan["interfaces"]),
                "steps": len(plan["steps"]),
            },
        )
        updates: RunState = {
            "agent_handles": {
                **(state.get("agent_handles") or {}),
                DRAFTER: handle.to_dict(),
            },
            "answer": None,
            "question": None,
            "question_agent": None,
            "implementation_plan": plan,
            # A gate's report was folded into the drafter's section;
            # consuming it here keeps it out of the implementer's fix
            # prompt when this relay reaches `code`.
            "check_report": None,
            "check_stage": None,
            # The plan's goal names what the run is doing.
            "summary": result.summary or plan["goal"],
        }
        if section is not None:
            # The relay's drafter round is complete: the next statically
            # selected agent is owed its round, and the plan it re-drafted
            # rides the state into those rounds.
            pop_relay(state, updates)
        return updates

    async def write_tests(state: RunState) -> RunState:
        """One testing round: a question, or the falsifying tests.

        The tester writes the tests that would falsify a buggy
        implementation of the drafter's plan — before any implementation
        exists, from the plan alone, at the paths the layout manifest
        declares as tests. Its context is frozen at `prepare` and carries
        only those paths, so the plan is the one input the round works
        from. A question pauses through `clarify` and the human's answer
        returns to this same session; anything the tester asked stays
        between it and the human. A done round validates every changed
        path against the declared test globs — a path outside them fails
        the run loudly, naming it — and the tests ride the run's single
        commit like any other workspace change. A rejection's relay
        re-enters this same session with the reviewer's tester section,
        or — when the section is `none` — with the drafter's re-validated
        plan, and the tests are rewritten against whichever moved.
        """
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Writing the tests", {"phase": "tester"})
        # A rejection's relay round reaches this node only when the
        # reviewer's feedback selected the tester; the section is the
        # round's whole input, never a fresh prompt from another role.
        section = relay_section(state, TESTER)

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        # The session persists across rounds; the handle rides the state.
        handle = await tester.open(run_id, emit=agent_emit)
        result = None
        for attempt in range(settings.agent_rate_limit_retries + 1):
            result = await tester.send(
                handle,
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                check_report=None,
                implementation_plan=state.get("implementation_plan"),
                review_feedback=section,
                workspace=Path(state["workspace"]),
                repo_context=state.get("repo_context_tests") or "",
                emit=agent_emit,
                run_id=run_id,
            )
            if result.status != "rate_limited":
                break
            if attempt < settings.agent_rate_limit_retries:
                wait = settings.agent_rate_limit_backoff * (attempt + 1)
                await emit(
                    run_id,
                    "log",
                    f"Rate limited; retrying in {wait}s",
                    {"stream": "system", "phase": "tester", "retry": attempt + 1},
                )
                await asyncio.sleep(wait)
        if result is not None and result.status == "rate_limited":
            raise RuntimeError(
                result.error or "the tester stayed rate-limited; try again later"
            )
        if result.status == "error":
            raise RuntimeError(result.error or "the tester failed")
        if result.status == "question":
            question = result.question or result.text or "Could you clarify what you want?"
            await emit(
                run_id,
                "phase.finished",
                "Waiting for clarification",
                {"phase": "tester", "status": "question"},
            )
            return {
                "agent_handles": {
                    **(state.get("agent_handles") or {}),
                    TESTER: handle.to_dict(),
                },
                # The answer was consumed by this round; the session keeps
                # every earlier question and answer in context.
                "answer": None,
                "question": question,
                # Who asked: the clarify resume routes the answer back into
                # the asking role's own session.
                "question_agent": TESTER,
            }
        if result.status != "done":
            raise RuntimeError(f"the tester returned an unknown status: {result.status}")

        # Parse-only, never the full validation: `prepare` already judged
        # the tree, and this re-read happens mid-run, while the run
        # itself is changing the tree. The declared test globs decide
        # what the tester may report — anything outside them fails the
        # run loudly, naming the path and the declared globs.
        view = role_view(TESTER, parse_layout(Path(state["workspace"])))
        offenders = [path for path in result.changed_files if view.owns(path) is None]
        if offenders:
            declared = ", ".join(view.include) or "none declared"
            raise RuntimeError(
                "the tester's changed_files must match a declared test glob; "
                f"outside them: {', '.join(offenders)} "
                f"(declared test globs: {declared})"
            )
        await emit(
            run_id,
            "phase.finished",
            "Tests ready",
            {"phase": "tester", "status": "done", "tests": list(result.changed_files)},
        )
        updates: RunState = {
            "agent_handles": {
                **(state.get("agent_handles") or {}),
                TESTER: handle.to_dict(),
            },
            "answer": None,
            "question": None,
            "question_agent": None,
        }
        if section is not None:
            # The relay's tester round is complete: the next statically
            # selected agent is owed its round against the tests as they
            # now stand.
            pop_relay(state, updates)
        return updates

    async def clarify(state: RunState) -> RunState:
        """Relay one role's question to the human, tagged for its return.

        The payload names who asked (`agent`) and where the answer returns
        (`return_to`), so the cockpit can say whose session the human is
        talking to; the routing itself reads `question_agent`, which the
        checkpoint carries across the pause.
        """
        question = state.get("question")
        if not question:
            return {"answer": None}
        run_id = state["run_id"]
        asker = str(state.get("question_agent") or IMPLEMENTER)
        if asker == DRAFTER:
            return_to = "draft"
        elif asker == TESTER:
            return_to = "tester"
        elif asker == REVIEWER:
            return_to = "agent_review"
        else:
            return_to = "code"
        await emit(run_id, "phase.started", "Clarification needed", {"phase": "clarify"})
        answer = interrupt(
            {
                "kind": "clarify",
                "title": f"The {asker} needs a clarification",
                "question": question,
                "agent": asker,
                "return_to": return_to,
            }
        )
        await emit(run_id, "phase.finished", "Clarified", {"phase": "clarify"})
        return {"answer": str(answer)}

    async def code(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Implementing", {"phase": "code"})
        # A rejection's relay round reaches this node only when the
        # reviewer's feedback selected the implementer — which every valid
        # rejection does, as its closer: the section is the round's own
        # input, or the `none` that frames the upstream change for it.
        section = relay_section(state, IMPLEMENTER)

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        # Open (or reattach to) the run's persistent session; the per-rebase
        # conflict counter rides with the handle across restarts.
        previous = handle_of(state)
        handle = await agent.open(run_id, emit=agent_emit)
        handle.attempts = previous.attempts

        check_report = state.get("check_report")
        if check_report:
            # The implementer never sees the raw gate report — a check's
            # output can quote the tester's tests. It is reduced to the
            # failure class and the source paths it names, fail closed;
            # the unsanitized report stays with the human (escalation)
            # and the event stream, never with this session.
            check_report = sanitize_report(check_report, Path(state["workspace"]))
        # An issue-driven run prompts the session with the content the
        # workflow pulled; a typed task keeps its own wording. Fix and
        # conflict rounds ignore the task in favor of their own report
        # prompts, so this stays the one place the entry point shows.
        prompt_task = state.get("issue_text") or state["task"]
        # The drafter's validated plan reaches this session's first-round
        # prompt — the implementer's own clarification rides in `answer`,
        # and the drafter's Q&A never crosses roles with the plan. A
        # rejection's relay round carries the plan as it now stands: the
        # relay's drafter may have re-drafted it upstream.
        implementation_plan = state.get("implementation_plan")
        result = None
        for attempt in range(settings.agent_rate_limit_retries + 1):
            result = await agent.send(
                handle,
                task=prompt_task,
                answer=state.get("answer"),
                check_report=check_report,
                implementation_plan=implementation_plan,
                review_feedback=section,
                workspace=Path(state["workspace"]),
                repo_context=state.get("repo_context_blind") or "",
                emit=agent_emit,
                run_id=run_id,
            )
            if result.status != "rate_limited":
                break
            if attempt < settings.agent_rate_limit_retries:
                wait = settings.agent_rate_limit_backoff * (attempt + 1)
                await emit(
                    run_id,
                    "log",
                    f"Rate limited; retrying in {wait}s",
                    {"stream": "system", "retry": attempt + 1},
                )
                await asyncio.sleep(wait)
        if result is not None and result.status == "rate_limited":
            raise RuntimeError(
                result.error or "the implementer stayed rate-limited; try again later"
            )
        if result.status == "error":
            raise RuntimeError(result.error or "the implementer failed")
        if result.status == "question" and not result.question:
            result.question = "Could you clarify what you want?"
        await emit(
            run_id,
            "phase.finished",
            "Implementation ready"
            if result.status != "question"
            else "Waiting for clarification",
            {"phase": "code", "status": result.status},
        )
        # A fresh round commits and then runs both gates; a failure-loop
        # relay does the same, since changing code after tests may
        # invalidate earlier checks.
        updates: RunState = {
            "agent_handle": handle.to_dict(),
            # Role-keyed: the implementer's session of this run, so a
            # clarification answer resumes this same session after the
            # pause — the handle must survive in the checkpoint.
            "agent_handles": {
                **(state.get("agent_handles") or {}),
                IMPLEMENTER: handle.to_dict(),
            },
            # The report was consumed by this send; the session keeps the
            # context even if the agent asks a question instead of fixing.
            "check_report": None,
            "check_stage": None,
            "summary": result.summary or result.text or "Change implemented",
            "question": result.question if result.status == "question" else None,
            # Who asked: the clarify resume routes the answer back into the
            # asking role's session — the drafter returns to `draft`, the
            # implementer to `code`.
            "question_agent": IMPLEMENTER if result.status == "question" else None,
        }
        if section is not None and result.status != "question":
            # The relay closes here — the implementer is every valid
            # rejection's last selected agent — so the rejection's
            # feedback is spent and the amended commit moves on to the
            # rebase and both gates before the reviewer judges again.
            pop_relay(state, updates)
        return updates

    async def _settle_base(
        state: RunState, provider: RepoProvider, phase: str
    ) -> tuple[RebaseResult, AgentHandle]:
        """Complete the move onto the latest selected base, without the human.

        The provider refreshes its mirror and replays the run branch onto the
        base here — once after commit, before either gate runs — so both gates
        judge the exact work that will be published, never a half-moved
        workspace. A conflict is resolved through the persistent
        implementer session: the stopped rebase is reported to it as the
        round's input, its file edits are staged, and the rebase is continued
        — repeating while the move reports new conflicts, bounded by
        `checks_attempts` sends per rebase. Conflicts never count as gate
        failures and never escalate. A question, an agent error, or an
        exhausted bound fails the run with the latest report; the cockpit is
        never interrupted mid-move, and no check runs before the move lands.

        Returns the settled `RebaseResult` and the (possibly reattached)
        session handle.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        repo = state.get("repo")

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        result = await provider.rebase(workspace, repo)
        if result.status != "conflict":
            return result, handle_of(state)

        previous = handle_of(state)
        handle = previous
        for send in range(1, settings.checks_attempts + 1):
            await emit(
                run_id,
                "log",
                f"The rebase onto {result.base_branch or 'the latest base'} "
                f"stopped with {len(result.conflicts)} conflict(s); the "
                f"implementer resolves them (round {send} of "
                f"{settings.checks_attempts}).",
                {
                    "stream": "system",
                    "phase": phase,
                    "conflicts": list(result.conflicts),
                    "round": send,
                },
            )
            # Reattach the persistent implementer. The conflict bound is its
            # own, per rebase; the failed-gate count is untouched.
            handle = await agent.open(run_id, emit=agent_emit)
            handle.attempts = previous.attempts
            report = ConflictReport(
                base_branch=result.base_branch,
                base_sha=result.base_sha,
                head_sha=result.head_sha,
                conflicts=list(result.conflicts),
                output=result.output,
            )
            outcome = None
            for attempt in range(settings.agent_rate_limit_retries + 1):
                outcome = await agent.send(
                    handle,
                    task=state["task"],
                    answer=None,
                    check_report=None,
                    conflict_report=report,
                    workspace=workspace,
                    # The conflict round is the implementer's too: its
                    # listing carries no test path either.
                    repo_context=state.get("repo_context_blind") or "",
                    emit=agent_emit,
                    run_id=run_id,
                )
                if outcome.status != "rate_limited":
                    break
                if attempt < settings.agent_rate_limit_retries:
                    wait = settings.agent_rate_limit_backoff * (attempt + 1)
                    await emit(
                        run_id,
                        "log",
                        f"Rate limited; retrying in {wait}s",
                        {"stream": "system", "phase": phase, "retry": attempt + 1},
                    )
                    await asyncio.sleep(wait)
            latest = result.output.strip()[:_REPORT_IN_EVENT]
            if outcome is not None and outcome.status == "rate_limited":
                raise RuntimeError(
                    outcome.error
                    or "the implementer stayed rate-limited while resolving the "
                    "rebase conflicts; try again later"
                )
            if outcome.status == "question":
                raise RuntimeError(
                    "the implementer asked a question during a rebase conflict "
                    "round; conflict rounds are autonomous, so the run fails "
                    f"instead of pausing for an answer: {outcome.question or outcome.text}"
                    f"\n\n{latest}"
                )
            if outcome.status == "error":
                raise RuntimeError(
                    (outcome.error or "the implementer failed to resolve the rebase conflicts")
                    + f"\n\n{latest}"
                )
            if outcome.status != "done":
                raise RuntimeError(
                    "the implementer returned an unknown status during a rebase "
                    f"conflict round: {outcome.status}"
                )
            result = await provider.continue_rebase(workspace, repo)
            if result.status != "conflict":
                await emit(
                    run_id,
                    "log",
                    "The rebase conflicts were resolved; the run branch now "
                    "sits on the latest base.",
                    {"stream": "system", "phase": phase},
                )
                return result, handle
        raise RuntimeError(
            "the rebase onto the latest base could not be completed within "
            f"{settings.checks_attempts} conflict-resolution attempt(s) by the "
            "implementer; the stopped rebase is left in the workspace with both "
            f"sides of every conflict:\n{result.output.strip()[:_REPORT_IN_EVENT]}"
        )

    async def _persist_move(
        state: RunState, provider: RepoProvider, result: RebaseResult, phase: str
    ) -> RunState:
        """Record a landed move: refreshed base, rewritten commit, diff metadata.

        A landed rebase reports the base it moved onto and where the run
        branch now sits. The refreshed `base_sha` is what every later diff —
        the commit's, the API's — is computed from, so it is persisted to the
        store right away. Since the rebase runs after `commit`, it always
        rewrites the run commit: the stale `commit_sha` is replaced and the
        committed diff metadata is recomputed against the moved base, so
        nothing recorded about the run points at a commit that no longer
        exists.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        base = result.base_sha
        head = result.head_sha
        old_base = state.get("base_sha")
        old_commit = state.get("commit_sha")
        base_moved = bool(base and base != old_base)
        rewritten = bool(old_commit and head and head != old_commit)
        if not base_moved and not rewritten:
            return {}
        updates: RunState = {}
        store_fields: dict = {}
        if base_moved:
            updates["base_sha"] = base
            store_fields["base_sha"] = base
        if rewritten:
            updates["commit_sha"] = head
            store_fields["commit_sha"] = head
            _, files = await provider.diff(
                workspace, base or old_base
            )
            updates["changed_files"] = files
        await store.update_run(run_id, **store_fields)
        if base_moved:
            await emit(
                run_id,
                "log",
                f"The base moved to {base[:10]}; the run branch was rebased "
                "onto it.",
                {"stream": "system", "phase": phase, "base_sha": base, "head_sha": head},
            )
        if rewritten:
            await emit(
                run_id,
                "log",
                f"The rebase rewrote the run commit {old_commit[:10]} → "
                f"{head[:10]}.",
                {"stream": "system", "phase": phase, "commit_sha": head, "base_sha": base},
            )
        return updates

    async def _gate(state: RunState, phase: str, stage: str) -> RunState:
        """Run one QA gate; on failure count it and authorize a drafter-led relay.

        Both gates run after the single post-commit rebase, so the work has
        already moved onto the latest base before any check executes. Stages
        with no checks stay skipped. A failed round increments the count; only
        the human's Continue resets it.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        # Repo-scoped checks take precedence: run only checks configured for
        # this repository (manual or discovered-then-saved). A repo with an
        # explicit (possibly empty) saved config uses that config.
        repo_checks, setup_command = await _load_repo_checks(store, state.get("repo"))
        specs = resolve_checks(settings, workspace, stage, repo_checks=repo_checks)
        if not specs:
            await emit(
                run_id, "phase.started", "Checks skipped", {"phase": phase, "skipped": True}
            )
            await emit(
                run_id,
                "phase.finished",
                "No checks configured",
                {"phase": phase, "skipped": True},
            )
            return {
                "check_report": None,
                "check_stage": None,
                "agent_handle": handle_of(state).to_dict(),
            }

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        handle = handle_of(state)
        updates: RunState = {}
        provider = provider_for(state)

        # "Repo touched" is determined statically (no agent): diff against the
        # recorded base branch/sha. Skip checks when nothing in the repo changed.
        # Includes committed and uncommitted workspace changes.
        base = state.get("base_sha")
        _, committed = await provider.diff(workspace, base)
        dirty = False
        has_uncommitted = getattr(provider, "has_uncommitted_changes", None)
        if has_uncommitted is not None:
            dirty = await has_uncommitted(workspace)
        else:
            # Conservative fallback for custom providers: do not skip checks.
            dirty = True
        if not committed and not dirty:
            await emit(
                run_id,
                "phase.finished",
                "No repo changes; checks skipped",
                {"phase": phase, "skipped": True, "reason": "repo_not_touched"},
            )
            return {
                **updates,
                "check_report": None,
                "check_stage": None,
                "agent_handle": handle.to_dict(),
            }

        label = "checks" if stage == PRECOMMIT else "tests"
        await emit(
            run_id,
            "phase.started",
            f"Running {label} checks ({len(specs)})",
            {"phase": phase, "checks": [spec.name for spec in specs], "stage": stage},
        )

        outcome = await gate.run(
            workspace,
            specs,
            run_id=run_id,
            emit=agent_emit,
            setup_command=setup_command,
        )
        if outcome.passed:
            await emit(
                run_id,
                "phase.finished",
                "Checks passed",
                {"phase": phase, "passed": True, "failed": []},
            )
            return {
                **updates,
                "check_report": None,
                "check_stage": None,
                "agent_handle": handle.to_dict(),
            }

        report = outcome.report
        failed = [result.name for result in outcome.failures]
        failures = (state.get("gate_failures") or 0) + 1
        await emit(
            run_id,
            "phase.finished",
            "Checks failed",
            {
                "phase": phase,
                "passed": False,
                "failed": failed,
                "gate_failures": failures,
                "report": report[:_REPORT_IN_EVENT],
            },
        )
        # A failing gate loops back to the drafter so the plan can be
        # revised before the relay re-runs (drafter → tester → implementer).
        # The reduced report is folded into the drafter's section; the
        # implementer never receives it as a fix prompt. The unsanitized
        # report stays in state for the human's escalation decision.
        sanitized = sanitize_report(report, workspace)
        feedback = (
            f"The {label} gate failed. Revise the implementation plan so "
            f"the gate can pass in this round.\n\n"
            f"{sanitized.strip()[:_REPORT_IN_EVENT]}"
        )
        return {
            **updates,
            "check_report": report,
            # The stage, not the phase name: escalation uses it to show the
            # failing gate's label in its question and in the event stream.
            "check_stage": stage,
            "gate_failures": failures,
            "agent_handle": handle.to_dict(),
            "review_feedback": {
                DRAFTER: feedback,
                TESTER: "none",
                IMPLEMENTER: "none",
            },
            "relay_agents": [DRAFTER, TESTER, IMPLEMENTER],
        }

    async def checks(state: RunState) -> RunState:
        return await _gate(state, "checks", PRECOMMIT)

    async def tests(state: RunState) -> RunState:
        return await _gate(state, "tests", PREPUSH)

    async def agent_review(state: RunState) -> RunState:
        """One reviewer round: a question, or the binary verdict.

        The reviewer is read-only, with the full repository view, and
        judges the run's diff against the authoritative prompt — the
        drafter's plan rides along as context only, never as an excuse. A
        question pauses through `clarify` and the answer returns to this
        same session; asking is never a rejection. A done round is binary:
        approval publishes, and a rejection validates whole — every relay
        agent's section present, at least one actionable — before it
        re-enters the relay at the first agent the feedback statically
        selects, counting as a failed round on the gates' own counter.
        An unshaped verdict fails the run loudly: the result protocol is
        a contract, and a verdict that silently loops without content is
        worse than a run that stops.
        """
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Agent review", {"phase": "agent_review"})

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        # The session persists across rounds — its own rejection and any
        # clarification ride its context — and the handle rides the state.
        handle = await reviewer.open(run_id, emit=agent_emit)
        # The judged artifact: the run's diff as it sits on the moved base,
        # the same diff the commit recorded and the API serves.
        diff, _files = await provider_for(state).diff(
            Path(state["workspace"]), state.get("base_sha")
        )
        result = None
        for attempt in range(settings.agent_rate_limit_retries + 1):
            result = await reviewer.send(
                handle,
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                check_report=None,
                implementation_plan=state.get("implementation_plan"),
                diff=diff,
                workspace=Path(state["workspace"]),
                # The read-only roles keep the full view: the reviewer
                # sees every path, tests included, exactly as the gates
                # judged them.
                repo_context=state.get("repo_context") or "",
                emit=agent_emit,
                run_id=run_id,
            )
            if result.status != "rate_limited":
                break
            if attempt < settings.agent_rate_limit_retries:
                wait = settings.agent_rate_limit_backoff * (attempt + 1)
                await emit(
                    run_id,
                    "log",
                    f"Rate limited; retrying in {wait}s",
                    {"stream": "system", "phase": "agent_review", "retry": attempt + 1},
                )
                await asyncio.sleep(wait)
        if result is not None and result.status == "rate_limited":
            raise RuntimeError(
                result.error or "the reviewer stayed rate-limited; try again later"
            )
        if result.status == "error":
            raise RuntimeError(result.error or "the reviewer failed")
        if result.status == "question":
            question = result.question or result.text or "Could you clarify what you want?"
            await emit(
                run_id,
                "phase.finished",
                "Waiting for clarification",
                {"phase": "agent_review", "status": "question"},
            )
            return {
                "agent_handles": {
                    **(state.get("agent_handles") or {}),
                    REVIEWER: handle.to_dict(),
                },
                # The answer was consumed by this round; the session keeps
                # every earlier question and answer in context.
                "answer": None,
                "question": question,
                # Who asked: the clarify resume routes the answer back into
                # the asking role's own session.
                "question_agent": REVIEWER,
            }
        if result.status != "done":
            raise RuntimeError(f"the reviewer returned an unknown status: {result.status}")

        if not isinstance(result.approved, bool):
            raise RuntimeError(
                "the reviewer returned no usable verdict; the result "
                "protocol requires approved true or false "
                f"(summary: {result.summary or result.text or 'none'})"
            )
        if result.approved:
            await emit(
                run_id,
                "phase.finished",
                "Approved",
                {"phase": "agent_review", "approved": True},
            )
            return {
                "agent_handles": {
                    **(state.get("agent_handles") or {}),
                    REVIEWER: handle.to_dict(),
                },
                "answer": None,
                "question": None,
                "question_agent": None,
                "review_approved": True,
                # Nothing of any earlier rejection survives an approval:
                # the relay completed and its feedback was spent.
                "review_feedback": None,
                "relay_agents": [],
            }

        sections = _validate_review(result)
        relay = _relay_order(sections)
        failures = (state.get("gate_failures") or 0) + 1
        await emit(
            run_id,
            "phase.finished",
            "Rejected — the relay re-runs: " + ", ".join(relay),
            {
                "phase": "agent_review",
                "approved": False,
                "feedback": sections,
                "relay": relay,
                "gate_failures": failures,
            },
        )
        return {
            "agent_handles": {
                **(state.get("agent_handles") or {}),
                REVIEWER: handle.to_dict(),
            },
            "answer": None,
            "question": None,
            "question_agent": None,
            "review_approved": False,
            "review_feedback": sections,
            "relay_agents": relay,
            # A rejection is a failed round on the same counter as the
            # gates: the amend-and-retry loop it starts is the one the
            # escalation threshold bounds.
            "gate_failures": failures,
        }

    async def rebase(state: RunState) -> RunState:
        """Move the one run commit onto the latest base before both gates.

        Runs immediately after `commit`. With no checks configured at either
        stage there is nothing to judge, so the move is skipped entirely.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        phase = "rebase"

        repo_checks, _ = await _load_repo_checks(store, state.get("repo"))
        precommit_specs = resolve_checks(settings, workspace, PRECOMMIT, repo_checks=repo_checks)
        prepush_specs = resolve_checks(settings, workspace, PREPUSH, repo_checks=repo_checks)
        if not precommit_specs and not prepush_specs:
            await emit(
                run_id, "phase.started", "Rebase skipped", {"phase": phase, "skipped": True}
            )
            await emit(
                run_id,
                "phase.finished",
                "No checks configured",
                {"phase": phase, "skipped": True},
            )
            return {"agent_handle": handle_of(state).to_dict()}

        await emit(
            run_id,
            "phase.started",
            "Rebasing onto latest base",
            {"phase": phase},
        )
        provider = provider_for(state)
        settled, handle = await _settle_base(state, provider, phase)
        updates = await _persist_move(state, provider, settled, phase)

        if settled.status == "noop":
            message = "Already on the latest base"
        elif settled.status == "complete":
            message = "Rebased onto the latest base"
        else:
            message = f"Rebase finished ({settled.status})"
        await emit(
            run_id,
            "phase.finished",
            message,
            {
                "phase": phase,
                "status": settled.status,
                "base_sha": (updates.get("base_sha") or state.get("base_sha")),
                "head_sha": settled.head_sha,
            },
        )
        updates["agent_handle"] = handle.to_dict()
        return updates

    async def escalation(state: RunState) -> RunState:
        """A failure loop reached the threshold: the human decides.

        The interrupt names its `origin` — the failing gate's stage label,
        or the reviewer — and carries that loop's failure feedback: the
        gate's report or the rejection's sections. That is deliberately
        nothing like a clarify's routing: an escalation parks the whole
        run on one decision, never one role's session. The answer is one
        of the listed choices (buttons in the cockpit; the respond API
        refuses anything else). An unrecognized value — only possible
        through tampered or legacy state — falls through to the
        non-destructive branch and the human is asked again.

        Continue behaves as if the human were not in the loop: the
        failed-round count resets and the rejection relay re-runs
        exactly as a below-threshold rejection's would, then the amended
        commit moves through commit → rebase → checks → tests →
        agent_review again. A reviewer origin reuses the reviewer's own
        sections and their static selection, untouched; a gate origin
        synthesizes the drafter-led feedback — the gate's loop is the
        drafter's to close — carrying the report already reduced to the
        implementer's view, so the round never depends on raw gate
        output. Either way the feedback is scoped to this one Continue:
        the relay spends it at `draft` for a gate or at the reviewer's
        selected role, and nothing downstream re-consumes it. Cancel ends
        the run as cancelled at escalation, which keeps it eligible to
        resume later for verification only.
        """
        run_id = state["run_id"]
        report = state.get("check_report") or ""
        stage_of_failure = state.get("check_stage")
        sections = state.get("review_feedback") or None
        failures = state.get("gate_failures") or 0
        payload: dict = {
            "kind": "graph_decision",
            "choices": list(GATE_CHOICES),
            "destructive": list(GATE_DESTRUCTIVE),
        }
        if stage_of_failure or report or not sections:
            # A failing gate reached the threshold; its report is the
            # failure feedback. Legacy or tampered state without either
            # lands here too, at the default gate, so the human still
            # gets the decision.
            stage = stage_of_failure or PRECOMMIT
            origin = (
                EscalationOrigin.TESTS if stage == PREPUSH else EscalationOrigin.CHECKS
            )
            phase = str(origin)
            payload["title"] = "QA gate keeps failing"
            payload["question"] = (
                f"The agent did not make the {phase} gate pass "
                f"{settings.escalation_threshold} time(s). Continue with "
                f"the drafter-led relay, or cancel the run?\n\n"
                f"{report.strip()[:_REPORT_IN_EVENT]}"
            )
            payload["origin"] = str(origin)
            payload["stage"] = stage
            started_data = {"phase": phase, "stage": stage, "origin": str(origin)}
            cancel_detail = (
                f"the gate failed {failures} time(s):\n"
                f"{report.strip()[:_REPORT_IN_EVENT]}"
            )
        else:
            # Repeated rejections reached the threshold; the sections are
            # the failure feedback, and the relay they statically selected
            # is what Continue re-runs.
            origin = EscalationOrigin.REVIEWER
            phase = "agent_review"
            relay = list(state.get("relay_agents") or [IMPLEMENTER])
            feedback = "\n\n".join(
                f"{role}: {section}" for role, section in sections.items()
            )
            payload["title"] = "The reviewer keeps rejecting"
            payload["question"] = (
                f"The reviewer rejected the change {failures} time(s). "
                f"Continue with the relay ({', '.join(relay)}), or cancel "
                f"the run?\n\n{feedback[:_REPORT_IN_EVENT]}"
            )
            payload["origin"] = str(origin)
            started_data = {"phase": phase, "origin": str(origin)}
            cancel_detail = (
                f"the reviewer rejected the change {failures} time(s):\n"
                f"{feedback[:_REPORT_IN_EVENT]}"
            )
        await emit(run_id, "phase.started", "Waiting for a decision", started_data)
        answer = interrupt(payload)
        if str(answer) == GATE_CANCEL:
            raise RunCancelled(
                f"cancelled by user at the {phase} escalation: {cancel_detail}"
            )
        await emit(
            run_id,
            "phase.finished",
            "Continuing after repeated failures",
            {"phase": phase, "decision": GATE_CONTINUE, "origin": str(origin)},
        )
        if origin is EscalationOrigin.REVIEWER:
            # The reviewer's own sections drive the relay, exactly as a
            # below-threshold rejection's would; the count reset is the
            # only difference Continue makes.
            return {"gate_failures": 0}
        sanitized = sanitize_report(report, Path(state["workspace"]))
        synthesized = (
            f"The human chose Continue at the {phase} escalation, after "
            f"the gate failed {failures} time(s). Revise the plan so the "
            f"gate can pass in this round.\n\n{sanitized.strip()[:_REPORT_IN_EVENT]}"
        )
        return {
            "gate_failures": 0,
            # The report is spent here, already reduced to the
            # implementer's view and folded into the drafter's section:
            # left in state it would ride the next code round as a fix
            # prompt instead of going through the drafter-led relay.
            "check_report": None,
            "check_stage": None,
            # Gate failures loop back to the drafter so the plan can be
            # revised before the relay re-runs.
            "review_feedback": {
                DRAFTER: synthesized,
                TESTER: "none",
                IMPLEMENTER: "none",
            },
            "relay_agents": [DRAFTER, TESTER, IMPLEMENTER],
        }

    async def commit(state: RunState) -> RunState:
        run_id = state["run_id"]
        # The run owns a single commit. The first round creates it; every fix
        # round amends it, so the published branch always shows one commit.
        amend = bool(state.get("commit_sha"))
        await emit(
            run_id,
            "phase.started",
            "Amending" if amend else "Committing",
            {"phase": "commit", "amend": amend},
        )
        workspace = Path(state["workspace"])
        provider = provider_for(state)
        branch, sha = await provider.commit(
            workspace, f"OpenFactory: {state['task'][:60]}", amend=amend
        )
        diff, files = await provider.diff(workspace, state.get("base_sha"))
        await emit(
            run_id,
            "phase.finished",
            "Amended" if amend else "Committed",
            {
                "phase": "commit",
                "amend": amend,
                "branch": branch,
                "commit_sha": sha,
                "files": files,
                "diff": diff[:200_000],
            },
        )
        return {
            "branch": branch,
            "commit_sha": sha,
            "changed_files": files,
        }

    async def publish(state: RunState) -> RunState:
        provider = provider_for(state)
        if not provider.supports_pull_requests or not state.get("repo"):
            return {}
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Publishing branch", {"phase": "publish"})
        title = state["task"].strip().splitlines()[0][:72] or "OpenFactory change"
        pr = await provider.publish(
            Path(state["workspace"]),
            repo_ref=state.get("repo"),
            title=title,
            body=_pr_body(state),
        )
        if pr is None:
            return {}
        await store.update_run(
            run_id,
            pr_url=pr.url,
            pr_number=pr.number,
            pr_state=pr.state,
        )
        await emit(
            run_id,
            "phase.finished",
            f"Opened PR #{pr.number}",
            {
                "phase": "publish",
                "pr_url": pr.url,
                "pr_number": pr.number,
                "pr_state": pr.state,
            },
        )
        return {
            "pr_url": pr.url,
            "pr_number": pr.number,
            "pr_state": pr.state,
        }

    async def pr_review(state: RunState) -> RunState:
        if not state.get("pr_number"):
            return {}
        if not settings.pr_review:
            return {"review_decision": PR_REVIEW_APPROVE}
        run_id = state["run_id"]
        await emit(
            run_id, "phase.started", "Waiting for review", {"phase": "pr_review"}
        )
        answer = interrupt(
            {
                "kind": "pr_review",
                "title": f"Review pull request #{state['pr_number']}",
                "question": (
                    f"PR #{state['pr_number']} is ready for review. Approve to merge "
                    "it, reject to close it, or leave it open for changes."
                ),
                "pr_url": state.get("pr_url"),
                "pr_number": state.get("pr_number"),
                "branch": state.get("branch"),
                "commit_sha": state.get("commit_sha"),
                "summary": state.get("summary"),
                "choices": list(PR_REVIEW_CHOICES),
                "destructive": list(PR_REVIEW_DESTRUCTIVE),
            }
        )
        await emit(
            run_id, "phase.finished", "Review received", {"phase": "pr_review"}
        )
        return {"review_decision": str(answer)}

    async def merge(state: RunState) -> RunState:
        number = state.get("pr_number")
        if not number:
            return {}
        run_id = state["run_id"]
        provider = provider_for(state)
        # The decision is one of the defined PR review choices — buttons in
        # the cockpit; the respond API refuses free text. An unrecognized
        # value (tampered or legacy state only) falls through to the
        # non-destructive branch: the PR is left open, never merged or closed.
        decision = str(state.get("review_decision") or "")
        if decision == PR_REVIEW_REJECT:
            await emit(run_id, "phase.started", f"Closing PR #{number}", {"phase": "merge"})
            pr = await provider.close_pull_request(state.get("repo"), int(number))
            await store.update_run(run_id, pr_state=pr.state or "closed")
            await emit(
                run_id,
                "phase.finished",
                f"Rejected PR #{number}",
                {"phase": "merge", "merged": False, "closed": True, "pr_number": number},
            )
            summary = state.get("summary") or "Change implemented"
            return {
                "pr_state": pr.state or "closed",
                "summary": f"{summary} (PR #{number} rejected and closed)",
            }
        if decision != PR_REVIEW_APPROVE:
            summary = state.get("summary") or "Change implemented"
            await store.update_run(run_id, pr_state="open")
            await emit(
                run_id,
                "phase.finished",
                f"PR #{number} left open",
                {"phase": "merge", "merged": False, "pr_number": number},
            )
            return {"summary": f"{summary} (PR #{number} left open)"}

        await emit(run_id, "phase.started", f"Merging PR #{number}", {"phase": "merge"})
        merged_sha = await provider.merge_pull_request(
            state.get("repo"), int(number), title=state["task"].splitlines()[0][:72]
        )
        await store.update_run(run_id, pr_state="merged", merged_sha=merged_sha or None)
        await emit(
            run_id,
            "phase.finished",
            f"Merged PR #{number}",
            {"phase": "merge", "merged": True, "pr_number": number, "merged_sha": merged_sha},
        )
        return {
            "pr_state": "merged",
            "merged_sha": merged_sha or None,
            "summary": f"Merged PR #{number}: {state.get('summary') or state['task']}",
        }

    async def done(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Finishing", {"phase": "done"})
        # Success path: the graph itself closes every persistent session it
        # checkpointed — each agent's instance of the run, through that
        # agent's own runner — so the workflow owns the cleanup. Failure
        # and cancellation paths close in the runner; anything still left
        # over is reconciled at startup.
        closers = {
            IMPLEMENTER: agent,
            DRAFTER: drafter,
            TESTER: tester,
            REVIEWER: reviewer,
        }
        for handle in handles_of(state):
            try:
                await closers.get(str(handle.agent or IMPLEMENTER), agent).close(handle)
            except Exception:  # noqa: BLE001 - never fail a finished run here
                await emit(
                    run_id,
                    "log",
                    f"Could not close the {handle.agent} agent session; the "
                    "startup reconciler will clean it up.",
                    {"stream": "system"},
                )
        await emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    def _relay_next(state: RunState, otherwise: str) -> str:
        """A rejection's relay continues with the next selected agent.

        Each relay node pops its own entry when its round completes, so
        the head here is the next agent the rejection still owes a round;
        an empty list means the relay is over and the normal path resumes.
        """
        remaining = state.get("relay_agents") or []
        if remaining:
            return RELAY_NODES.get(str(remaining[0]), otherwise)
        return otherwise

    def after_draft(state: RunState) -> str:
        if state.get("question"):
            return "clarify"
        # A relay round out of `draft` may owe the tester nothing — the
        # reviewer's feedback can skip straight to the implementer.
        return _relay_next(state, "tester")

    def after_tester(state: RunState) -> str:
        if state.get("question"):
            return "clarify"
        return _relay_next(state, "code")

    def after_code(state: RunState) -> str:
        if state.get("question"):
            return "clarify"
        # The implementer closes every valid rejection, so a relay round
        # out of `code` always resumes the normal path; the branch stays
        # for the same reason the pop does — the state, not the node,
        # owns the relay's order.
        return _relay_next(state, "commit")

    def after_clarify(state: RunState) -> str:
        """The answer returns to the asking role's own session."""
        asker = state.get("question_agent")
        if asker == DRAFTER:
            return "draft"
        if asker == TESTER:
            return "tester"
        if asker == REVIEWER:
            return "agent_review"
        return "code"

    def after_gate(state: RunState, next_ok: str) -> str:
        if state.get("check_report"):
            failures = state.get("gate_failures") or 0
            if failures >= settings.escalation_threshold:
                return "escalation"
            # A failed gate loops back to the drafter so the plan can be
            # revised before the implementer makes another attempt.
            return "draft"
        return next_ok

    def after_checks(state: RunState) -> str:
        return after_gate(state, "tests")

    def after_tests(state: RunState) -> str:
        # Both gates passed: the reviewer judges every run here, whether
        # or not a pull request will follow — the verdict gates the work,
        # not the publication.
        return after_gate(state, "agent_review")

    def after_agent_review(state: RunState) -> str:
        """The verdict's four exits: ask, publish, relay, or escalate."""
        if state.get("question"):
            return "clarify"
        if state.get("review_approved"):
            provider = provider_for(state)
            if provider.supports_pull_requests and state.get("repo"):
                return "publish"
            # Nothing to publish: the approved work is the run's whole
            # deliverable, and the run ends here.
            return "done"
        # A rejection counts on the gates' own counter, so the threshold
        # bounds this loop exactly as it bounds a failing gate: below it
        # the relay re-runs at once, at it the human decides first.
        failures = state.get("gate_failures") or 0
        if failures >= settings.escalation_threshold:
            return "escalation"
        remaining = state.get("relay_agents") or []
        if remaining:
            return RELAY_NODES.get(str(remaining[0]), "code")
        # Only tampered or legacy state reaches here; the non-destructive
        # fallback is the implementer's round, the relay's closer.
        return "code"

    def after_escalation(state: RunState) -> str:
        """Continue re-enters the relay the origin selected.

        A reviewer origin kept the rejection's own static selection; a
        gate origin synthesized the drafter-led relay. Cancel never
        routes — the node raised, and the runner ends the run.
        """
        remaining = state.get("relay_agents") or []
        if remaining:
            return RELAY_NODES.get(str(remaining[0]), "code")
        # Only tampered or legacy state reaches here; the non-destructive
        # fallback is the implementer's round, the relay's closer.
        return "code"

    def after_pr_review(state: RunState) -> str:
        return "merge" if state.get("pr_number") else "done"

    graph = StateGraph(RunState)
    # Every node checks cancellation on entry; there is no guard phase.
    for name, node in (
        ("prepare", prepare),
        ("draft", draft),
        ("tester", write_tests),
        ("clarify", clarify),
        ("code", code),
        ("commit", commit),
        ("rebase", rebase),
        ("checks", checks),
        ("tests", tests),
        ("agent_review", agent_review),
        ("escalation", escalation),
        ("publish", publish),
        ("pr_review", pr_review),
        ("merge", merge),
        ("done", done),
    ):
        graph.add_node(name, guarded(name, node))

    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "draft")
    graph.add_conditional_edges(
        "draft", after_draft, {"clarify": "clarify", "tester": "tester", "code": "code"}
    )
    graph.add_conditional_edges(
        "tester", after_tester, {"clarify": "clarify", "code": "code"}
    )
    graph.add_conditional_edges(
        "code", after_code, {"clarify": "clarify", "commit": "commit"}
    )
    # A clarification answer is context, not a failed gate: it never
    # escalates, and it returns to whichever role's session asked.
    graph.add_conditional_edges(
        "clarify",
        after_clarify,
        {
            "draft": "draft",
            "tester": "tester",
            "code": "code",
            "agent_review": "agent_review",
        },
    )
    graph.add_edge("commit", "rebase")
    graph.add_edge("rebase", "checks")
    graph.add_conditional_edges(
        "checks",
        after_checks,
        {"draft": "draft", "code": "code", "escalation": "escalation", "tests": "tests"},
    )
    graph.add_conditional_edges(
        "tests",
        after_tests,
        {
            "draft": "draft",
            "code": "code",
            "escalation": "escalation",
            "agent_review": "agent_review",
        },
    )
    # The verdict's four exits: a question through `clarify`, approval on
    # to publication (or straight to `done` with nothing to publish), a
    # rejection below the threshold back into the relay — the first
    # statically selected agent's own node, the same nodes a
    # clarification answer returns to — and a rejection at the threshold
    # to the human's Continue-or-Cancel decision.
    graph.add_conditional_edges(
        "agent_review",
        after_agent_review,
        {
            "clarify": "clarify",
            "publish": "publish",
            "done": "done",
            "draft": "draft",
            "tester": "tester",
            "code": "code",
            "escalation": "escalation",
        },
    )
    # Continue resets the failed-round count and re-enters the relay the
    # origin selected — the reviewer's own agents, or the drafter-led
    # relay a gate synthesized feedback for, the report folded into the
    # drafter's section already reduced to the implementer's view. Cancel
    # ends the run in the node, eligible to resume later for verification
    # only.
    graph.add_conditional_edges(
        "escalation",
        after_escalation,
        {"draft": "draft", "tester": "tester", "code": "code"},
    )
    graph.add_edge("publish", "pr_review")
    graph.add_conditional_edges(
        "pr_review", after_pr_review, {"merge": "merge", "done": "done"}
    )
    graph.add_edge("merge", "done")
    graph.add_edge("done", END)

    return graph.compile(checkpointer=checkpointer)
