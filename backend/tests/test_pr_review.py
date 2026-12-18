"""The pull-request review flow: only the defined choices act on the PR —
an approval merges, a rejection closes, and prose leaves it open.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.github import PullRequest
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.models import (
    Interrupt,
    InterruptStatus,
    Run,
    RunCreate,
    RunStatus,
)
from openfactory.store import Store
from openfactory.testing import FakeAgent, FixtureRepoProvider

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakePRProvider(FixtureRepoProvider):
    """A fixture repository that can publish, merge, and close PR #9."""

    name = "fakepr"
    supports_pull_requests = True

    async def issue_context(self, repo_ref: str | None, issue: str | None) -> str:
        return "Issue: Add a report"

    async def publish(
        self, workspace: Path, *, repo_ref: str | None, title: str, body: str
    ) -> PullRequest | None:
        return PullRequest(number=9, url="https://example.test/pull/9", state="open")

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str
    ) -> str:
        assert number == 9
        return "merged-sha"

    async def close_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        assert number == 9
        return PullRequest(number=number, url="https://example.test/pull/9", state="closed")

    async def sync_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        return PullRequest(number=number, url="https://example.test/pull/9", state="merged")


register_repo_provider("fakepr", FakePRProvider)


@pytest.fixture
def pr_review_settings(tmp_path: Path) -> Settings:
    """A test-factory process whose repository can publish pull requests."""
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        mirrors_dir=tmp_path / "mirrors",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        testing=True,
        repo_connector="fakepr",
    )
    settings.ensure_dirs()
    return settings


def the_runner(settings: Settings, store: Store, checkpointer: object) -> GraphRunner:
    """The graph, driven by the deterministic test agent."""
    return GraphRunner(
        settings, store, EventRecorder(store, EventBus()), FakeAgent(settings), checkpointer
    )


async def given_a_run_awaiting_pr_review(
    settings: Settings, store: Store, checkpointer: object, *, issue: str | None = None
) -> Interrupt:
    """A run that coded its change, answered its agent question, and now
    holds PR #9 up for review."""
    runner = the_runner(settings, store, checkpointer)
    run = await store.create_run(
        RunCreate(task="Add pagination", repo="owner/name", issue=issue)
    )

    claimed = await store.claim_next()
    assert claimed is not None
    await runner.execute(claimed)
    pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
    assert [item.kind.value for item in pending] == ["agent_question"]
    await store.answer_interrupt(run.id, pending[0].id, "Yes, add tests")

    resumed = await store.claim_next()
    assert resumed is not None
    await runner.execute(resumed)

    reviewed = await store.get_run(run.id)
    assert reviewed is not None
    assert reviewed.status is RunStatus.NEEDS_INPUT
    assert reviewed.pr_number == 9
    assert reviewed.pr_url == "https://example.test/pull/9"
    pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
    assert pending[0].kind.value == "pr_review"
    return pending[0]


async def when_the_review_is_answered(
    settings: Settings, store: Store, checkpointer: object, review: Interrupt, answer: str
) -> Run:
    """The user answers the review, and the resumed run runs to its end."""
    await store.answer_interrupt(review.run_id, review.id, answer)
    resumed = await store.claim_next()
    assert resumed is not None
    await the_runner(settings, store, checkpointer).execute(resumed)

    finished = await store.get_run(review.run_id)
    assert finished is not None
    return finished


async def test_an_approval_merges_the_pull_request(pr_review_settings: Settings) -> None:
    # given a run holding PR #9 up for review
    store = Store(pr_review_settings.db_path)
    await store.init()
    async with AsyncSqliteSaver.from_conn_string(
        str(pr_review_settings.checkpoints_db)
    ) as checkpointer:
        review = await given_a_run_awaiting_pr_review(
            pr_review_settings, store, checkpointer, issue="3"
        )

        # when the reviewer approves and asks for a merge
        finished = await when_the_review_is_answered(
            pr_review_settings, store, checkpointer, review, "Approve and merge"
        )

    # then the run succeeds with the PR merged
    assert finished.status is RunStatus.SUCCEEDED
    assert finished.pr_state == "merged"
    assert finished.merged_sha == "merged-sha"
    assert "Merged PR #9" in (finished.summary or "")


async def test_a_rejection_closes_the_pull_request(pr_review_settings: Settings) -> None:
    # given a run holding PR #9 up for review, with the destructive choice
    # among the offered ones
    store = Store(pr_review_settings.db_path)
    await store.init()
    async with AsyncSqliteSaver.from_conn_string(
        str(pr_review_settings.checkpoints_db)
    ) as checkpointer:
        review = await given_a_run_awaiting_pr_review(pr_review_settings, store, checkpointer)
        assert "Reject and close" in review.payload["choices"]

        # when the reviewer rejects the change
        finished = await when_the_review_is_answered(
            pr_review_settings, store, checkpointer, review, "Reject and close"
        )

    # then the run succeeds with the PR closed and nothing merged
    assert finished.status is RunStatus.SUCCEEDED
    assert finished.pr_state == "closed"
    assert finished.merged_sha is None
    assert "rejected" in (finished.summary or "")

    merge_events = [
        event
        for event in await store.list_events(finished.id)
        if event.type == "phase.finished" and event.data.get("phase") == "merge"
    ]
    assert merge_events
    assert merge_events[-1].data.get("closed") is True
    assert merge_events[-1].data.get("merged") is False


async def test_free_text_leaves_the_pull_request_open(
    pr_review_settings: Settings,
) -> None:
    """Only the defined choices decide a review — never free text.

    The old behavior matched answer prefixes ("lgtm", "reject", …) to merge or
    close the PR; free text is now reserved for agents, so prose falls through
    to the non-destructive branch and the PR is left open.
    """
    # given a run holding PR #9 up for review, whose destructive choice is
    # marked in the payload (the cockpit styles exactly these as danger
    # buttons instead of guessing from the label)
    store = Store(pr_review_settings.db_path)
    await store.init()
    async with AsyncSqliteSaver.from_conn_string(
        str(pr_review_settings.checkpoints_db)
    ) as checkpointer:
        review = await given_a_run_awaiting_pr_review(pr_review_settings, store, checkpointer)
        assert review.payload["destructive"] == ["Reject and close"]

        # when the reviewer answers with prose that used to read as
        # "approve" via prefix matching
        finished = await when_the_review_is_answered(
            pr_review_settings, store, checkpointer, review, "lgtm, ship it please"
        )

    # then the run took the non-destructive branch: no merge, no close —
    # the PR is simply left open.
    assert finished.status is RunStatus.SUCCEEDED
    assert finished.pr_state == "open"
    assert finished.merged_sha is None
    assert "left open" in (finished.summary or "")
