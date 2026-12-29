"""Node steps both workflow graphs share."""

from __future__ import annotations

from pathlib import Path

from ..config import Settings
from ..connectors.repos import RepoProvider
from ..store import Store
from .state import RunState


class RunCancelled(Exception):
    """Raised on node entry (or at escalation) when the user cancels a run."""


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
