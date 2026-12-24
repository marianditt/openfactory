"""The GitHub-issue entry point: the picker listing and the dispatch rules.

Selecting an issue is the third way an implement run begins. The listing is
title-grade — the issue's content is pulled by the workflow when the
selected issue's run executes, never handed to the cockpit — and a
dispatched issue must name a number and must not plan: the plan workflow's
input is the idea itself.
"""

from __future__ import annotations

import pytest

from openfactory.connectors.github import IssueSummary
from openfactory.testing import FixtureRepoProvider


class ListingProvider(FixtureRepoProvider):
    """A fixture repository that can list issues, standing in for GitHub."""

    name = "listing"
    supports_issue_listing = True

    async def list_open_issues(self, repo_ref: str | None) -> list[IssueSummary]:  # noqa: ARG002
        return [
            IssueSummary(
                number=12,
                title="Stream the report API",
                url="https://github.test/owner/name/issues/12",
                labels=["feature"],
            ),
            IssueSummary(
                number=3,
                title="Add pagination",
                url="https://github.test/owner/name/issues/3",
            ),
        ]


@pytest.fixture
def listing_provider(api_stack, monkeypatch: pytest.MonkeyPatch) -> ListingProvider:
    """The connected repository answers issue listings from a canned list."""
    provider = ListingProvider(api_stack.settings)
    monkeypatch.setattr(
        "openfactory.api.routes.get_repo_provider", lambda settings, repo: provider  # noqa: ARG005
    )
    return provider


@pytest.mark.usefixtures("listing_provider")
async def test_the_picker_lists_the_open_issues(api_client) -> None:
    response = await api_client.get("/api/issues?repo=owner/name")

    assert response.status_code == 200
    issues = response.json()
    assert [issue["number"] for issue in issues] == [12, 3]
    assert issues[0]["title"] == "Stream the report API"
    assert issues[0]["url"] == "https://github.test/owner/name/issues/12"
    assert issues[0]["labels"] == ["feature"]
    # title-grade: the issue's content never travels with the listing
    assert set(issues[0]) == {"number", "title", "url", "labels"}


async def test_the_listing_needs_a_connected_repository(api_client) -> None:
    response = await api_client.get("/api/issues")

    assert response.status_code == 400
    assert "repository" in response.json()["detail"].lower()


async def test_a_provider_without_issues_is_a_conflict(api_stack, api_client, monkeypatch) -> None:
    """The directory/fixture provider has no issue source to list."""
    provider = FixtureRepoProvider(api_stack.settings)
    monkeypatch.setattr(
        "openfactory.api.routes.get_repo_provider", lambda settings, repo: provider  # noqa: ARG005
    )

    response = await api_client.get("/api/issues?repo=owner/name")

    assert response.status_code == 409


async def test_a_selected_issue_must_name_a_number(api_client) -> None:
    response = await api_client.post(
        "/api/runs", json={"task": "Fix it", "issue": "not-a-number"}
    )

    assert response.status_code == 400
    assert "issue number" in response.json()["detail"]


async def test_a_plan_run_cannot_be_dispatched_from_an_issue(api_client) -> None:
    response = await api_client.post(
        "/api/runs",
        json={"task": "A reporting feature", "issue": "3", "workflow": "plan"},
    )

    assert response.status_code == 400
    assert "implement" in response.json()["detail"]


async def test_a_selected_issue_dispatches_an_implement_run(api_stack, api_client) -> None:
    """The cockpit's pick: a short label task plus the issue it stands for."""
    response = await api_client.post(
        "/api/runs",
        json={"task": "Issue #12: Stream the report API", "issue": "#12"},
    )

    assert response.status_code == 201
    run = response.json()
    assert run["issue"] == "#12"
    assert run["workflow"] == "implement"
    assert api_stack.worker.woke is True
