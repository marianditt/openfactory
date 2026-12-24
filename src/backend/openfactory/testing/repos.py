"""Fixture repository provider for the test factory.

Copies a local template repository into a job workspace. Production code never
imports it, and constructing it requires ``Settings.testing``.
"""

from __future__ import annotations

from pathlib import Path

from ..config import Settings
from ..connectors.github import PullRequest
from ..connectors.repos import DirectoryRepoProvider, GitError, RebaseResult


class FixtureRepoProvider(DirectoryRepoProvider):
    """Provide code from a local template repository."""

    name = "fixture"
    supports_pull_requests = False

    def __init__(self, settings: Settings, source: Path | None = None) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FixtureRepoProvider belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production configuration."
            )
        super().__init__(settings, source or settings.fixture_repo)

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:  # noqa: ARG002 - interface signature
        """The local template is the whole upstream: rebasing is a no-op.

        Graph-level tests can therefore call `rebase` on fixture workspaces and
        get the same explicit ``noop`` answer any provider without an upstream
        reports, instead of an error or a silent skip.
        """
        return await self._rebase_noop(
            workspace,
            "the fixture provider copies a local template repository; "
            "there is no upstream to rebase onto",
        )

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str  # noqa: ARG002 - interface signature
    ) -> str:
        raise GitError("the fixture provider does not support pull requests")

    async def close_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:  # noqa: ARG002 - interface signature
        raise GitError("the fixture provider does not support pull requests")

    async def sync_pull_request(self, repo_ref: str | None, number: int):  # noqa: ARG002 - interface signature
        raise GitError("the fixture provider does not support pull requests")
