"""Headless OpenCode agent executed inside the Docker sandbox.

One persistent session per (run, agent) — the runner is role-specific. The
runner protocol (``open`` / ``send`` / ``close`` / ``close_run``) maps onto
the ``AgentRuntime``: each send starts a fresh container that continues the
same OpenCode session, so a clarification answer, a failing check report, or
a rebase-conflict report arrives with the full conversation still in context.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from ..config import Settings
from ..connectors.models import switch_model_id
from ..layout import Layout, LayoutError, parse_layout
from ..opencode.bundle import (
    AGENT_MODEL_ALIASES,
    OPENCODE_AGENTS,
    WORKSPACE_FS_AGENTS,
    parse_result,
    write_bundle,
)
from ..sandbox import SandboxError
from ..views import workspace_scope
from .base import AgentHandle, AgentResult, ConflictReport, EmitFn
from .runtime import AgentRuntime, AgentRuntimeError, SendOutcome


def _error_message(payload: object) -> str | None:
    """Return the message from an OpenCode NDJSON error event, if any."""
    if not isinstance(payload, dict) or payload.get("type") != "error":
        return None
    detail = payload.get("error")
    message = detail.get("message") if isinstance(detail, dict) else detail
    if isinstance(message, str) and message.strip():
        return message.strip()
    return None


def implement_prompt(
    task: str,
    answer: str | None,
    repo_context: str,
    implementation_plan: dict | None = None,
) -> str:
    """The implementer's first round: the input, the plan, the goal, the
    outcome line.

    The how — boundaries, round policies, and the exact protocol shapes —
    lives in the injected skill alone; the prompt only frames this round.
    The drafter's validated plan rides along when one exists — this
    implementer's own clarification, not the drafter's, is the only Q&A in
    the frame, because a plan and its drafting conversation are different
    things and only the plan crosses roles. The frame also names the one
    boundary this round cannot state too plainly: the tests are the
    tester's, and no declared test path is in this session's view.
    """
    plan_block = ""
    if implementation_plan:
        # The rendered lines carry the template's own indent so `dedent`
        # strips the whole prompt uniformly; blank lines inside the plan
        # stay truly empty, which dedent ignores for the margin.
        plan_block = (
            f"\n        <implementation_plan>\n"
            f"{textwrap.indent(_render_plan(implementation_plan), 8 * ' ')}\n"
            f"        </implementation_plan>"
        )
    return textwrap.dedent(
        f"""\
        Implement the following engineering task in this repository.

        <task>
        {task.strip()}
        </task>
        {plan_block}
        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <clarification>
        {answer or "No clarification was needed."}
        </clarification>

        The tests are the tester's: every declared test path is outside your
        view, and you never read or write one.

        Focus on the implementation and end with the OPENFACTORY_RESULT line.
        """
    )


def _render_plan(plan: dict) -> str:
    """The validated plan as plain text an implementer can follow.

    The dict is already validated whole by the draft node; this only lays
    it out. Pseudo code is marked guidance only — the implementer may
    deviate from it freely.
    """
    lines = [f"Goal: {plan.get('goal', '')}", ""]
    interfaces = plan.get("interfaces") or []
    if interfaces:
        lines.append("Interfaces:")
        for item in interfaces:
            lines.append(f"- {item.get('signature', '')} ({item.get('location', '')})")
            contract = str(item.get("contract") or "").strip()
            if contract:
                lines.append(f"  contract: {contract}")
    sections = (
        ("Acceptance criteria:", "acceptance_criteria"),
        ("Steps:", "steps"),
        ("Known bugs to cover with regression tests:", "known_bugs"),
    )
    for heading, key in sections:
        entries = plan.get(key) or []
        if entries:
            lines.append("")
            lines.append(heading)
            lines.extend(f"- {entry}" for entry in entries)
    pseudo = str(plan.get("pseudo_code") or "").strip()
    if pseudo:
        lines.append("")
        lines.append("Pseudo code (guidance only — you may deviate freely):")
        lines.append(pseudo)
    return "\n".join(lines).strip()


def plan_prompt(task: str, answer: str | None, repo_context: str) -> str:
    """The planner's next interview round: the idea and the latest answer.

    The how — the interview and plan rules and the exact protocol shapes —
    lives in the injected skill alone; the prompt only frames this round.
    """
    return textwrap.dedent(
        f"""\
        Refine the following feature idea into a plan of issues.

        <idea>
        {task.strip()}
        </idea>

        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <latest_answer>
        {answer or "No answer yet — this is the first round."}
        </latest_answer>

        This continues an interview: earlier questions and answers are already
        in the session. Consider everything said so far.

        End with the OPENFACTORY_RESULT line.
        """
    )


def draft_prompt(task: str, answer: str | None, repo_context: str) -> str:
    """The drafter's next drafting round: the input and the latest answer.

    The how — the plan's shape and the exact result protocol — lives in the
    injected skill alone; the prompt only frames this round. A clarification
    answer returns to this same session, never to another agent as a fresh
    prompt.
    """
    return textwrap.dedent(
        f"""\
        Draft the implementation plan for the following engineering task.

        <task>
        {task.strip()}
        </task>

        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <latest_answer>
        {answer or "No answer yet — this is the first round."}
        </latest_answer>

        This continues the session: earlier questions and answers are already
        in it. Consider everything said so far.

        End with the OPENFACTORY_RESULT line.
        """
    )


def tester_prompt(
    task: str,
    answer: str | None,
    repo_context: str,
    implementation_plan: dict | None = None,
) -> str:
    """The tester's round: the drafter's plan is the prompt.

    The how — the falsifying-test contract and the exact result protocol
    shapes — lives in the injected skill alone; the prompt only frames
    this round. The plan is the whole input: the tester works from it,
    never from an implementation, and the task wording that produced the
    plan stays with the drafter's session — which is why ``task`` is
    accepted and never rendered. The frame also names the one boundary
    this round cannot state too plainly: only the declared test paths are
    in this session's view.
    """
    plan_block = ""
    if implementation_plan:
        # The rendered lines carry the template's own indent so `dedent`
        # strips the whole prompt uniformly; blank lines inside the plan
        # stay truly empty, which dedent ignores for the margin.
        plan_block = (
            f"\n        <implementation_plan>\n"
            f"{textwrap.indent(_render_plan(implementation_plan), 8 * ' ')}\n"
            f"        </implementation_plan>"
        )
    return textwrap.dedent(
        f"""\
        Write the tests that would falsify the following plan's implementation.

        {plan_block}
        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <clarification>
        {answer or "No clarification was needed."}
        </clarification>

        Only the declared test paths are in your view: write test files
        there, and nowhere else.

        End with the OPENFACTORY_RESULT line.
        """
    )


def review_prompt(
    task: str,
    answer: str | None,
    repo_context: str,
    implementation_plan: dict | None = None,
    diff: str | None = None,
) -> str:
    """The reviewer's round: the authoritative prompt, the plan as
    context, the diff, the repository, and the latest answer.

    The how — what outranks what, and the exact verdict shapes — lives in
    the injected skill alone; the prompt only frames this round. The task
    is authoritative and the drafter's plan rides along as context only —
    the one ranking the frame itself states, because a plan must never
    excuse a change that misses the prompt. The diff is the change as it
    sits; the repository around it is mounted in full.
    """
    plan_block = ""
    if implementation_plan:
        # The rendered lines carry the template's own indent so `dedent`
        # strips the whole prompt uniformly; blank lines inside the plan
        # stay truly empty, which dedent ignores for the margin.
        plan_block = (
            f"\n        <implementation_plan>\n"
            f"{textwrap.indent(_render_plan(implementation_plan), 8 * ' ')}\n"
            f"        </implementation_plan>"
        )
    return textwrap.dedent(
        f"""\
        Judge the following change production-ready.

        <task>
        {task.strip()}
        </task>
        {plan_block}
        <diff>
        {(diff or "").strip() or "(the run changed nothing)"}
        </diff>
        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <clarification>
        {answer or "No clarification was needed."}
        </clarification>

        The task is authoritative: the plan above is context only — use it
        to understand the intent, never to excuse a change that misses the
        task. Judge the change as it sits in the code.

        End with the OPENFACTORY_RESULT line.
        """
    )


def redraft_prompt(feedback: str) -> str:
    """The drafter's rejection round: its own section is the input.

    The how — the plan's shape and the exact result protocol — lives in
    the injected skill alone; the prompt only frames this round. The
    reviewer judged the plan out of line with the task, and the drafter
    re-drafts against the same authoritative prompt, in the same session
    that drafted the rejected plan.
    """
    return textwrap.dedent(
        f"""\
        The reviewer rejected the change, and this section is addressed to
        you:

        <review_feedback>
        {feedback.strip()}
        </review_feedback>

        Re-draft the implementation plan for the original task so the
        rejected defect cannot recur. This continues the session: the task,
        your earlier plan, and the reviewer's verdict are already in it.

        End with the OPENFACTORY_RESULT line.
        """
    )


def retest_prompt(feedback: str, implementation_plan: dict | None = None) -> str:
    """The tester's rejection round: its section, or the plan that moved.

    The how — the falsifying-test contract and the exact result protocol
    shapes — lives in the injected skill alone; the prompt only frames
    this round. A `none` section means the reviewer addressed nothing to
    the tester: the drafter re-planned upstream, and the tests must be
    rewritten against the new plan, which rides along rendered.
    """
    plan_block = ""
    if implementation_plan:
        # The rendered lines carry the template's own indent so `dedent`
        # strips the whole prompt uniformly; blank lines inside the plan
        # stay truly empty, which dedent ignores for the margin.
        plan_block = (
            f"\n        <implementation_plan>\n"
            f"{textwrap.indent(_render_plan(implementation_plan), 8 * ' ')}\n"
            f"        </implementation_plan>"
        )
    if feedback.strip().lower() == "none":
        return textwrap.dedent(
            f"""\
        The reviewer rejected the change. Nothing is addressed to you
        directly — the drafter re-planned upstream — and the tests you
        wrote must follow the plan as it now stands.
        {plan_block}

        Rewrite the tests that would falsify the new plan's
        implementation, at the declared test paths. Only the declared
        test paths are in your view, as ever.

        End with the OPENFACTORY_RESULT line.
            """
        )
    return textwrap.dedent(
        f"""\
        The reviewer rejected the change, and this section is addressed to
        you:

        <review_feedback>
        {feedback.strip()}
        </review_feedback>
        {plan_block}

        Rewrite the tests that would falsify the plan's implementation so
        the rejected defect cannot recur, at the declared test paths. Only
        the declared test paths are in your view, as ever.

        End with the OPENFACTORY_RESULT line.
        """
    )


def recode_prompt(feedback: str, implementation_plan: dict | None = None) -> str:
    """The implementer's rejection round: its section, or the relay that
    moved upstream of it.

    The how — the information barrier and the exact result protocol —
    lives in the injected skill alone; the prompt only frames this round.
    A `none` section means the reviewer addressed nothing to the
    implementer: the plan or the tests changed upstream, and its round is
    to redo the implementation against the plan as it now stands, which
    rides along rendered. The tests stay the tester's either way: no
    declared test path is in this session's view.
    """
    plan_block = ""
    if implementation_plan:
        # The rendered lines carry the template's own indent so `dedent`
        # strips the whole prompt uniformly; blank lines inside the plan
        # stay truly empty, which dedent ignores for the margin.
        plan_block = (
            f"\n        <implementation_plan>\n"
            f"{textwrap.indent(_render_plan(implementation_plan), 8 * ' ')}\n"
            f"        </implementation_plan>"
        )
    if feedback.strip().lower() == "none":
        return textwrap.dedent(
            f"""\
        The reviewer rejected the change. Nothing is addressed to you
        directly — the relay upstream of you changed — and the plan
        your implementation followed has changed with it.
        {plan_block}

        Redo the implementation against the plan as it now stands, so
        the change as it sits meets the task. The tests are the
        tester's, as ever: every declared test path is outside your
        view.

        End with the OPENFACTORY_RESULT line.
            """
        )
    return textwrap.dedent(
        f"""\
        The reviewer rejected the change, and this section is addressed to
        you:

        <review_feedback>
        {feedback.strip()}
        </review_feedback>
        {plan_block}

        Fix the implementation so the rejected defect cannot recur,
        without breaking the original task. The tests are the tester's,
        as ever: every declared test path is outside your view. This
        continues the session: your earlier rounds and the reviewer's
        verdict are already in it.

        End with the OPENFACTORY_RESULT line.
        """
    )


def fix_prompt(report: str) -> str:
    return textwrap.dedent(
        f"""\
        The static checks below failed for the change you just made.
        Fix the reported failures without breaking the original task. The
        report is already reduced to your view: the failing checks, and at
        most the source paths and lines they flagged. Test paths, test
        names, and raw tool output never appear in it, and nothing you
        could act on was removed. When the report names no source path,
        re-verify your change against the plan instead of guessing.

        <check_report>
        {report.strip()}
        </check_report>

        The same checks re-run after your reply. End with the
        OPENFACTORY_RESULT line.
        """
    )


def conflict_prompt(report: ConflictReport) -> str:
    """The rebase-conflict round: the report is the input, the resolution
    contract lives in the injected skill, and the automation owns staging and
    continuing the rebase once the session replies with the done sentinel."""
    base = report.base_branch or "the configured base branch"
    base_sha = report.base_sha or "unknown"
    head = report.head_sha or "unknown"
    paths = "\n".join(f"- {path}" for path in report.conflicts) or "- (none reported)"
    output = report.output.strip() or "The rebase reported no further diagnostics."
    return (
        f"""\
The rebase of this workspace onto the latest base stopped with conflicts,
and this round is yours: resolve them autonomously.

<rebase_conflict>
Base branch: {base}
Base sha: {base_sha}
Workspace head: {head}
Conflicted paths:
{paths}

{output}
</rebase_conflict>

Resolve every reported conflict, and finish with the normal done sentinel,
an OPENFACTORY_RESULT line whose status is "done".
"""
    )


class OpenCodeAgent:
    def __init__(self, settings: Settings, *, store=None, agent: str = "implementer") -> None:
        if agent not in OPENCODE_AGENTS:
            raise ValueError(
                f"unknown factory agent {agent!r} (choose from {sorted(OPENCODE_AGENTS)})"
            )
        self.settings = settings
        self.store = store
        self.agent = agent
        self.runtime = AgentRuntime(settings, store=store)

    async def _model_id(self) -> str | None:
        """The gateway model for this run's sends.

        The operator's per-agent choice (database) wins over the connector
        default; it rides the gateway's `switch/` namespace so no gateway
        restart is needed. The OpenCode alias stays stable per agent
        (`factory/coder`, `factory/planner`, `factory/drafter`, …).
        """
        if self.store is None:
            return None
        chosen = await self.store.get_agent_model(self.agent)
        if not chosen:
            return None
        return switch_model_id(chosen)

    def _command(self, agent: str, model: str, session_id: str, prompt: str) -> list[str]:
        return [
            "opencode",
            "run",
            "--standalone",
            "--archived",
            "--auto",
            "--format",
            "json",
            "--session",
            session_id,
            "--agent",
            agent,
            "--model",
            model,
            prompt,
        ]

    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        return await self.runtime.open(run_id, emit=emit, agent=self.agent)

    def _tool_scope(self, workspace: Path) -> dict | None:
        """The bulk tool's bounds for this role, from the layout manifest.

        The same declared globs that bound the role's view bound the tool,
        so no selector can reach through the view. Parsing alone — never
        the full validation — because `prepare` already validated the
        tree and this re-read happens mid-run, while the run itself is
        changing the tree. A manifest broken mid-flight degrades to the
        empty registry, which is the no-contract view: the tester may
        touch nothing, and the implementer keeps the full view — exactly
        the view a workspace that declares no tests grants it.
        """
        if self.agent not in WORKSPACE_FS_AGENTS:
            return None
        try:
            layout = parse_layout(workspace)
        except LayoutError:
            layout = Layout(apps=())
        return workspace_scope(self.agent, layout)

    async def send(
        self,
        handle: AgentHandle,
        *,
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        implementation_plan: dict | None = None,
        review_feedback: str | None = None,
        diff: str | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        model_id = await self._model_id()
        alias = AGENT_MODEL_ALIASES[self.agent]
        planner = self.agent == "planner"
        drafter = self.agent == "drafter"
        tester = self.agent == "tester"
        reviewer = self.agent == "reviewer"
        # This agent's alias binding only: every other agent's entry keeps
        # its default, so a switch never rewrites the whole picker. The
        # bulk tool's scope rides along, generated from the workspace's
        # own layout manifest.
        write_bundle(
            workspace,
            self.settings,
            model_bindings={alias: model_id} if model_id else None,
            agent=self.agent,
            workspace_tool_scope=self._tool_scope(workspace),
        )
        # The most specific input selects the prompt: a rebase conflict is
        # its own autonomous round, never a fix or a first implementation;
        # a reviewer rejection addressed to this role is its own round
        # before any role prompt applies. The drafter's validated plan
        # reaches the implementer's and the tester's first rounds only —
        # fix and conflict rounds keep their own report prompts, the
        # drafter never sees a plan, and the tester never sees the task
        # wording that produced it. The reviewer judges the diff against
        # the authoritative prompt, with the plan as context only.
        if conflict_report:
            prompt = conflict_prompt(conflict_report)
        elif check_report:
            prompt = fix_prompt(check_report)
        elif review_feedback:
            # A rejection's relay round: this role's own section, or the
            # upstream change when the section is the explicit "none".
            # The re-drafted plan rides along for the relay's downstream
            # roles; the drafter owns the plan, so its round never carries
            # one.
            if drafter:
                prompt = redraft_prompt(review_feedback)
            elif tester:
                prompt = retest_prompt(review_feedback, implementation_plan)
            else:
                prompt = recode_prompt(review_feedback, implementation_plan)
        elif reviewer:
            prompt = review_prompt(task, answer, repo_context, implementation_plan, diff)
        elif planner:
            prompt = plan_prompt(task, answer, repo_context)
        elif drafter:
            prompt = draft_prompt(task, answer, repo_context)
        elif tester:
            prompt = tester_prompt(task, answer, repo_context, implementation_plan)
        else:
            prompt = implement_prompt(task, answer, repo_context, implementation_plan)
        command = self._command(
            OPENCODE_AGENTS[self.agent],
            self.settings.model_alias_for(self.agent),
            handle.session_id,
            prompt,
        )
        await emit(
            "log",
            f"Continuing sandboxed OpenCode session {handle.session_id[:18]}",
            {
                "stream": "system",
                "command": " ".join(command[:-1]) + " <prompt>",
                "fix_round": bool(check_report),
                "conflict_round": bool(conflict_report),
                "model": model_id or alias,
            },
        )

        errors: list[str] = []

        async def on_line(line: str) -> None:
            if not line.strip():
                return
            # NDJSON events are mostly noise; surface the human-readable parts.
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                await emit("log", line, {"stream": "opencode"})
                return
            error = _error_message(payload)
            if error:
                errors.append(error)
                await emit("error", error, {"stream": "opencode"})
                return
            if payload.get("type") == "error":
                return
            part = payload.get("part")
            text = None
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
            if text is None:
                text = payload.get("text") or payload.get("content")
            if isinstance(text, str) and text.strip():
                await emit("log", text.strip(), {"stream": "opencode"})

        try:
            outcome = await self.runtime.send(
                handle,
                command,
                workspace,
                run_id=run_id or handle.instance_id,
                emit=emit,
                on_line=on_line,
            )
        except (AgentRuntimeError, SandboxError) as exc:
            return AgentResult(status="error", error=str(exc), text=str(exc))

        if outcome.stderr.strip():
            await emit("log", outcome.stderr.strip()[-4000:], {"stream": "stderr"})
        return self._result(outcome, errors)

    def _result(self, outcome: SendOutcome, errors: list[str]) -> AgentResult:
        stderr_tail = outcome.stderr.strip()[-4000:]
        if outcome.rate_limited:
            detail = (
                errors[-1]
                if errors
                else (stderr_tail or "the gateway rate limited the agent")
            )
            return AgentResult(status="rate_limited", error=detail, text=outcome.stdout)
        if outcome.returncode != 0:
            message = f"opencode exited with code {outcome.returncode}"
            detail = errors[-1] if errors else stderr_tail
            if detail:
                message = f"{message}: {detail}"
            return AgentResult(status="error", error=message, text=outcome.stdout)
        return parse_result(outcome.stdout)

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        await self.runtime.close(handle, emit=emit)

    async def close_run(self, run_id: str, *, emit: EmitFn | None = None) -> None:
        await self.runtime.close_run(run_id, emit=emit)
