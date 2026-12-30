"""Node steps both workflow graphs share."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from langgraph.errors import GraphInterrupt

from ..agents.base import (
    AgentFailure,
    AgentResult,
    AgentRunner,
    AgentSend,
    Blocked,
    Violation,
    refused,
)
from ..config import Settings
from ..connectors.repos import RepoProvider
from ..factory_results import factory_result, reference, violation_result
from ..messages import Change, Message
from ..models import BrokenRule
from ..steps import StepFolders
from ..store import Store
from ..views import inventory, inventory_changes
from .state import RunState

# The rules that a message breaks in the state the run is in.
Judge = Callable[[Message], list[Violation]]


class RunCancelled(Exception):
    """Raised on node entry (or at escalation) when the user cancels a run."""


def guarded(store: Store, name: str, fn):
    """One step of the run: its folder, and no start after a cancellation.

    A node that asks the human runs again from its beginning with the answer.
    A node that raises says why in its result and leaves its step open: the run
    ends with it and closes it.
    """

    async def node(state: RunState) -> RunState:
        run_id = state["run_id"]
        if await store.is_cancel_requested(run_id):
            raise RunCancelled(f"cancelled by user before {name}")
        store.steps.begin(run_id, name)
        try:
            updates = await fn(state)
        except GraphInterrupt:
            store.steps.wait(run_id)
            raise
        except RunCancelled:
            raise
        except Exception as exc:
            reason = str(exc).strip() or type(exc).__name__
            step = store.steps.number(run_id)
            store.steps.put(run_id, factory_result(step, "unavailable", reason))
            raise
        # Such a round did not get through; it is repeated in a later step.
        repeated = updates.get("blocked") or updates.get("broken_rule")
        store.steps.end(run_id, "failed" if repeated else "done")
        return updates

    node.__name__ = name
    return node


async def send_round(
    runner: AgentRunner,
    emit,
    *,
    steps: StepFolders,
    request: AgentSend,
    judge: Judge | None = None,
) -> AgentResult:
    """One round of an agent, with a second attempt when it broke a rule.

    The agent keeps its conversation, so it can correct itself without losing
    anything. `judge` names the rules that a message breaks in the state the
    run is in. An `invalid` failure means that the second attempt broke one, too.
    """
    run_id = request.run_id
    steps.receive(run_id, request.for_role(runner.agent).files)
    request = request.model_copy(update={"step": steps.number(run_id)})
    result = await _judged(runner, emit, steps, request, judge)
    if not isinstance(result, AgentFailure) or result.status != "invalid":
        return result
    await emit(
        "log",
        f"The {result.agent.label} broke a rule; asking once more",
        {"stream": "system", "phase": str(result.agent), "reason": result.error},
    )
    # The correction is a section of its own in the next inbox, never in the
    # human's voice, and whatever the human said stays beside it.
    again = request.model_copy(update={"correction": result.error})
    return await _judged(runner, emit, steps, again, judge)


async def _judged(runner: AgentRunner, emit, steps, request: AgentSend, judge) -> AgentResult:
    result = await runner.send(request=request, emit=emit)
    if isinstance(result, AgentFailure) or judge is None:
        return result
    if violations := judge(result):
        steps.end_attempt(request.run_id, "invalid_result")
        return refused(runner.agent, violations)
    return result


def derived_changes(workspace: Path, before: dict[str, str]) -> list[Change]:
    """What a round changed; the agent never reports it itself."""
    after = inventory(workspace)
    return [
        Change(
            path=path,
            change="added" if path not in before
            else "deleted" if path not in after
            else "modified",
        )
        for path in inventory_changes(before, after)
    ]


def failed_round(
    steps: StepFolders,
    state: RunState,
    failure: AgentFailure,
    baseline: dict[str, str] | None = None,
) -> RunState:
    """End the run, or hand the round to the human when only they can go on.

    The round's input stays in state, so continuing repeats the round as it
    was. `baseline` is the workspace before a delegate's round began: the
    changes it already made still count as its own.
    """
    if failure.status == "error":
        raise RuntimeError(failure.error)
    if failure.status == "invalid":
        run_id = state["run_id"]
        changes = derived_changes(Path(state["workspace"]), baseline) if baseline else []
        result = violation_result(steps.number(run_id), failure, changes)
        return {
            "question": None,
            "question_agent": None,
            "broken_rule": BrokenRule(
                role=str(failure.agent),
                result=steps.put(run_id, result),
                back_to=failure.agent.phase,
            ),
            "round_baseline": baseline,
        }
    return {
        "question": None,
        "question_agent": str(failure.agent),
        "blocked": Blocked(reason=failure.error, retry_at=failure.retry_at),
        "round_baseline": baseline,
    }


def received(steps: StepFolders, run_id: str, *files: str | None) -> dict[str, Message]:
    """The messages in these files, oldest first; a missing file is none."""
    messages = {file: steps.message(run_id, file) for file in files if file}
    # A step can hold both a question and its answer.
    return dict(sorted(messages.items(), key=lambda item: (item[1].step, item[1].time)))


async def prepare_workspace(
    settings: Settings, emit, state: RunState, provider: RepoProvider
) -> tuple[Path, str]:
    """Check the run's repository out; its workspace and base commit."""
    run_id = state["run_id"]
    await emit(run_id, "phase.started", "Preparing workspace", {"phase": "prepare"})
    workspace = (settings.workspaces_dir / run_id).resolve()
    return workspace, await provider.prepare(workspace, state.get("repo"))


async def finish_prepare(
    store: Store, emit, state: RunState, updates: RunState, provider: RepoProvider
) -> RunState:
    """Record the base commit, and report the workspace ready."""
    run_id, base_sha = state["run_id"], updates["base_sha"]
    result = factory_result(
        store.steps.number(run_id),
        "ok",
        f"Checked out {state.get('repo') or 'the project'}",
        references=reference("base", base_sha) + reference("issue", state.get("issue")),
    )
    store.steps.put(run_id, result)
    await store.update_run(run_id, base_sha=base_sha)
    await emit(
        run_id,
        "phase.finished",
        "Workspace ready",
        {"phase": "prepare", "base_sha": base_sha, "provider": provider.name},
    )
    return updates
