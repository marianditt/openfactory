"""Node steps both workflow graphs share."""

from __future__ import annotations

from pathlib import Path

from ..config import Settings
from ..connectors.repos import RepoProvider
from ..store import Store
from .state import RunState


class RunCancelled(Exception):
    """Raised on node entry (or at escalation) when the user cancels a run."""


def choice_and_remark(answer: object) -> tuple[str, str | None]:
    """A decision's answer: its choice, and the human's remark beside it.

    The runner resumes with the bare choice, or with a dict carrying both. The
    choice is only ever compared with the listed ones, never parsed as prose.
    """
    if not isinstance(answer, dict):
        return str(answer), None
    return str(answer.get("choice") or ""), str(answer.get("prompt") or "").strip() or None


def joined_remarks(*remarks: str | None) -> str | None:
    """What the human said and no agent has read yet, oldest first."""
    return "\n\n".join(remark for remark in remarks if remark) or None


def guarded(store: Store, name: str, fn):
    """Check cancellation on entry to every node, without a guard phase."""

    async def node(state: RunState) -> RunState:
        if await store.is_cancel_requested(state["run_id"]):
            raise RunCancelled(f"cancelled by user before {name}")
        return await fn(state)

    node.__name__ = name
    return node


async def prepare_workspace(
    settings: Settings, emit, state: RunState, provider: RepoProvider
) -> tuple[Path, str]:
    """Check the run's repository out; its workspace and base commit."""
    run_id = state["run_id"]
    await emit(run_id, "phase.started", "Preparing workspace", {"phase": "prepare"})
    workspace = (settings.workspaces_dir / run_id).resolve()
    return workspace, await provider.prepare(workspace, state.get("repo"))


async def finish_prepare(
    store: Store, emit, run_id: str, updates: RunState, provider: RepoProvider
) -> RunState:
    """Record the base commit and report the workspace ready."""
    base_sha = updates["base_sha"]
    await store.update_run(run_id, base_sha=base_sha)
    await emit(
        run_id,
        "phase.finished",
        "Workspace ready",
        {"phase": "prepare", "base_sha": base_sha, "provider": provider.name},
    )
    return updates
