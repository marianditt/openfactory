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
    OPENCODE_AGENTS,
    WORKSPACE_FS_AGENTS,
    parse_result,
    write_bundle,
)
from ..sandbox import SandboxError
from ..views import workspace_scope
from .base import (
    AgentFailure,
    AgentHandle,
    AgentResult,
    AgentRole,
    AgentSend,
    ConflictReport,
    DelegateResult,
    EmitFn,
)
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


def _brief_block(brief: str | None) -> str:
    """Render the orchestrator's relayed brief, if one exists."""
    if not brief:
        return ""
    return f"\n        <brief>\n{textwrap.indent(brief.strip(), 8 * ' ')}\n        </brief>"


def _delegate_result_block(result: DelegateResult | None) -> str:
    """Render the previous delegate round's report-back, if one exists.

    This is all the orchestrator sees of that round — the delegate's
    session never crosses roles. It arrives on the rounds that follow a
    delegate, so the orchestrator can decide what happens next from the
    work's actual result.
    """
    if result is None:
        return ""
    files = (
        "\n".join(f"            - {path}" for path in result.changed_files)
        or "            - (none reported)"
    )
    return (
        f"\n        <delegate_result>\n"
        f"        Role: {result.role}\n"
        f"        Summary: {result.summary.strip()}\n"
        f"        Changed files:\n"
        f"{files}\n"
        f"        </delegate_result>"
    )


def orchestrate_prompt(
    task: str,
    answer: str | None,
    repo_context: str,
    delegate_result: DelegateResult | None = None,
) -> str:
    """The orchestrator's initial or clarification round: the input and answer.

    The how — routing and relaying rules and the exact result protocol —
    lives in the injected skill alone; the prompt only frames this round. A
    clarification answer returns to this same session, never to another agent
    as a fresh prompt.
    """
    return textwrap.dedent(
        f"""\
        Route the following engineering task: delegate to the tester or the
        implementer with a brief, or — once their work is complete — commit
        it.
{_delegate_result_block(delegate_result)}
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
        in it, and the repository context reflects every change made so far.
        Consider everything said so far, then decide the next step.

        Make the OPENFACTORY_RESULT line your entire final message.
        """
    )


def orchestrate_check_prompt(
    report: str,
    answer: str | None,
    repo_context: str,
    delegate_result: DelegateResult | None = None,
) -> str:
    """The orchestrator's failed-gate round: the raw check report is its input.

    Only the orchestrator, the human, and the event stream see this report.
    The orchestrator decides who fixes what and relays a per-role brief;
    no raw gate output crosses into a delegate's session.
    """
    return textwrap.dedent(
        f"""\
        The static checks failed. Decide which delegate should fix the
        failure and write its brief.
{_delegate_result_block(delegate_result)}
        <check_report>
        {report.strip()}
        </check_report>

        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <latest_answer>
        {answer or "No clarification was needed."}
        </latest_answer>

        Relay only what the chosen delegate needs: declared paths may be
        named as pointers, but never paste source content into a tester
        brief or test content into an implementer brief. This continues
        the session.

        Make the OPENFACTORY_RESULT line your entire final message.
        """
    )


def orchestrate_rejection_prompt(
    feedback: str,
    answer: str | None,
    repo_context: str,
    delegate_result: DelegateResult | None = None,
) -> str:
    """The orchestrator's reviewer-rejection round: the reviewer's sections."""
    return textwrap.dedent(
        f"""\
        The reviewer rejected the change. Decide which delegate — the tester,
        the implementer, or both in sequence — should address it, and write
        the brief for the delegate you choose now.
{_delegate_result_block(delegate_result)}
        <review_feedback>
        {feedback.strip()}
        </review_feedback>

        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <latest_answer>
        {answer or "No clarification was needed."}
        </latest_answer>

        Relay only what the chosen delegate needs; declared paths may be
        named as pointers, but never paste test content into an implementer
        brief. This continues the session.

        Make the OPENFACTORY_RESULT line your entire final message.
        """
    )


def orchestrate_conflict_prompt(
    report: ConflictReport,
    answer: str | None,
    repo_context: str,
    delegate_result: DelegateResult | None = None,
) -> str:
    """The orchestrator's rebase-conflict round: the raw conflict report."""
    base = report.base_branch or "the configured base branch"
    base_sha = report.base_sha or "unknown"
    head = report.head_sha or "unknown"
    paths = "\n".join(f"- {path}" for path in report.conflicts) or "- (none reported)"
    output = report.output.strip() or "The rebase reported no further diagnostics."
    return textwrap.dedent(
        f"""\
        The rebase onto the latest base stopped with conflicts. Decide which
        delegate — the tester, the implementer, or both — resolves them, and
        write the brief for the delegate you choose now. Ask the human only
        when the delegation is unclear. Committing is not available until the
        conflicts are resolved and the rebase has continued.
{_delegate_result_block(delegate_result)}
        <rebase_conflict>
        Base branch: {base}
        Base sha: {base_sha}
        Workspace head: {head}
        Conflicted paths:
        {paths}

        {output}
        </rebase_conflict>

        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <latest_answer>
        {answer or "No clarification was needed."}
        </latest_answer>

        Relay only what the chosen delegate needs; declared paths may be
        named as pointers, but never paste test content into an implementer
        brief. This continues the session.

        Make the OPENFACTORY_RESULT line your entire final message.
        """
    )


def brief_prompt(
    brief: str, answer: str | None, repo_context: str, *, role: AgentRole
) -> str:
    """A delegate's round: the orchestrator's relayed brief is the whole input.

    The how — boundaries, round policies, and the exact result protocol —
    lives in the injected skill alone; the prompt only frames this round and
    names the information barrier that this role cannot state too plainly.
    Raw reports and the reviewer's sections never reach this session.
    """
    barrier = (
        "Only the declared test paths are in your view: write test files "
        "there, and nowhere else."
        if role == AgentRole.TESTER
        else "The tests are the tester's: every declared test path is outside "
        "your view, and you never read or write one."
    )
    return textwrap.dedent(
        f"""\
        Work from the brief the orchestrator relayed to you.
        {_brief_block(brief)}
        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <clarification>
        {answer or "No clarification was needed."}
        </clarification>

        {barrier}

        Make the OPENFACTORY_RESULT line your entire final message.
        """
    )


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

        Make the OPENFACTORY_RESULT line your entire final message.
        """
    )


def review_prompt(
    task: str,
    answer: str | None,
    repo_context: str,
    diff: str | None = None,
) -> str:
    """The reviewer's round: the authoritative prompt, the diff, and the repo.

    The how — what outranks what, and the exact verdict shapes — lives in
    the injected skill alone; the prompt only frames this round. The task is
    authoritative: no brief, report, or delegate conversation crosses into
    this session. The diff is the change as it sits; the repository around it
    is mounted in full.
    """
    return textwrap.dedent(
        f"""\
        Judge the following change production-ready.

        <task>
        {task.strip()}
        </task>
        <diff>
        {(diff or "").strip() or "(the run changed nothing)"}
        </diff>
        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <clarification>
        {answer or "No clarification was needed."}
        </clarification>

        The task is authoritative. Judge the change as it sits in the code.

        Make the OPENFACTORY_RESULT line your entire final message.
        """
    )


class OpenCodeAgent:
    def __init__(
        self, settings: Settings, *, store=None, agent: AgentRole = AgentRole.IMPLEMENTER
    ) -> None:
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
        (`factory/<role>` for every role in the roster).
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
        request: AgentSend,
        emit: EmitFn,
    ) -> AgentResult:
        # The typed input is scoped to this role before any prompt is built:
        # delegates can never receive a raw gate report, reviewer sections,
        # or a conflict report, and the reviewer never receives a brief.
        input = request.for_role(self.agent)
        model_id = await self._model_id()
        alias = str(self.agent)
        planner = self.agent == AgentRole.PLANNER
        orchestrator = self.agent == AgentRole.ORCHESTRATOR
        reviewer = self.agent == AgentRole.REVIEWER
        # This agent's alias binding only: every other agent's entry keeps
        # its default, so a switch never rewrites the whole picker. The
        # bulk tool's scope rides along, generated from the workspace's
        # own layout manifest.
        write_bundle(
            input.workspace,
            self.settings,
            model_bindings={alias: model_id} if model_id else None,
            agent=self.agent,
            workspace_tool_scope=self._tool_scope(input.workspace),
        )
        # The most specific input selects the prompt. The orchestrator alone
        # receives raw check reports, reviewer sections, conflict reports,
        # and the previous delegate's report-back; delegates receive only
        # the relayed brief. The reviewer judges the authoritative task
        # against the diff, with no brief or report in its session.
        if orchestrator:
            if input.conflict_report:
                prompt = orchestrate_conflict_prompt(
                    input.conflict_report,
                    input.answer,
                    input.repo_context,
                    input.delegate_result,
                )
            elif input.check_report:
                prompt = orchestrate_check_prompt(
                    input.check_report,
                    input.answer,
                    input.repo_context,
                    input.delegate_result,
                )
            elif input.review_feedback:
                prompt = orchestrate_rejection_prompt(
                    input.review_feedback,
                    input.answer,
                    input.repo_context,
                    input.delegate_result,
                )
            else:
                prompt = orchestrate_prompt(
                    input.task,
                    input.answer,
                    input.repo_context,
                    input.delegate_result,
                )
        elif reviewer:
            prompt = review_prompt(
                input.task, input.answer, input.repo_context, input.diff
            )
        elif planner:
            prompt = plan_prompt(input.task, input.answer, input.repo_context)
        else:
            prompt = brief_prompt(
                input.brief or "", input.answer, input.repo_context, role=self.agent
            )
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
                "fix_round": bool(input.check_report) and orchestrator,
                "conflict_round": bool(input.conflict_report) and orchestrator,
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
                input.workspace,
                run_id=input.run_id or handle.instance_id,
                emit=emit,
                on_line=on_line,
            )
        except (AgentRuntimeError, SandboxError) as exc:
            return AgentFailure(
                status="error", agent=self.agent, error=str(exc), text=str(exc)
            )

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
            return AgentFailure(
                status="rate_limited",
                agent=self.agent,
                error=detail,
                text=outcome.stdout,
            )
        if outcome.returncode != 0:
            detail = errors[-1] if errors else (stderr_tail or "the agent failed")
            return AgentFailure(
                status="error", agent=self.agent, error=detail, text=outcome.stdout
            )
        return parse_result(outcome.stdout, agent=self.agent)
