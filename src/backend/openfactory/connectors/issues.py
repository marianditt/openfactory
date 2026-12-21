"""Issue trackers: where planned work is filed.

Exactly like a repo connector is the source of code, an issue tracker is the
destination of planned work. The plan workflow depends on the
``IssueTracker`` protocol — never on GitHub — so a Jira or Azure DevOps
connector can register later without touching the graph: implement the
protocol, call ``register_issue_tracker``, and select it with
``OPENFACTORY_ISSUE_TRACKER``.

Production ships the GitHub tracker; the test factory adds a fake. The repo
under work stays a per-run parameter, so one tracker can file issues in any
repository it can see.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ..config import Settings
from .github import GitHubClient, GitHubError, RepoRef, grouping_label, parse_repo_ref


class IssueTrackerError(RuntimeError):
    pass


@dataclass
class CreatedIssue:
    """One filed issue: what the workflow shows back to the human."""

    number: int | None
    url: str
    title: str = ""
    label: str | None = None
    label_warning: str | None = None


class IssueTracker(Protocol):
    name: str

    async def create_issue(
        self,
        repo_ref: str | None,
        *,
        title: str,
        body: str,
        label: str | None = None,
    ) -> CreatedIssue:
        """File one issue in `repo_ref`; return its link.

        `label` is the plan's grouping label — derived from the goal title and
        made safe for the tracker. On GitHub it is created when missing and
        applied to the issue; trackers without native labels keep it in the
        body or ignore it — the graph always records it on the run, so the
        cockpit can group either way.
        """


class GitHubIssueTracker:
    """File issues through the GitHub REST API (POST /repos/{owner}/{repo}/issues)."""

    name = "github"

    def __init__(self, settings: Settings, client: GitHubClient | None = None) -> None:
        self.settings = settings
        self.github = client or GitHubClient(settings)

    def _ref(self, repo_ref: str | None) -> RepoRef:
        if not repo_ref:
            raise IssueTrackerError(
                "the GitHub issue tracker needs a repository such as 'owner/name'"
            )
        try:
            return parse_repo_ref(repo_ref)
        except GitHubError as exc:
            raise IssueTrackerError(str(exc)) from exc

    async def create_issue(
        self,
        repo_ref: str | None,
        *,
        title: str,
        body: str,
        label: str | None = None,
    ) -> CreatedIssue:
        ref = self._ref(repo_ref)
        # GitHub caps label names at 50 characters, while plan goal titles may
        # be much longer. Derive a label that fits before touching the API.
        safe_label = grouping_label(label)
        label_warning: str | None = None
        if safe_label:
            try:
                # Naming a missing label on a new issue fails with 422, so the
                # grouping label exists before the issue names it.
                await self.github.ensure_label(ref, safe_label)
            except GitHubError as exc:
                # A labelling problem must never block the issue itself: file
                # it without the label and surface the warning to the human.
                label_warning = f"grouping label {safe_label!r} was not applied: {exc}"
                safe_label = None
        try:
            payload = await self.github.create_issue(
                ref, title=title, body=body, labels=[safe_label] if safe_label else None
            )
        except GitHubError as exc:
            raise IssueTrackerError(str(exc)) from exc
        url = str(payload.get("html_url") or payload.get("url") or "")
        if not url:
            # Issues are only useful as links; a tracker response without one
            # is a contract violation the human must hear about.
            raise IssueTrackerError("GitHub created the issue but returned no URL")
        return CreatedIssue(
            number=payload.get("number"),
            url=url,
            title=str(payload.get("title") or title),
            label=safe_label,
            label_warning=label_warning,
        )


_TRACKER_FACTORIES: dict[str, Callable[[Settings], IssueTracker]] = {
    "github": GitHubIssueTracker,
}


def register_issue_tracker(
    name: str, factory: Callable[[Settings], IssueTracker]
) -> None:
    _TRACKER_FACTORIES[name] = factory


def available_issue_trackers() -> dict[str, Callable[[Settings], IssueTracker]]:
    return dict(_TRACKER_FACTORIES)


def get_issue_tracker(settings: Settings) -> IssueTracker:
    """The configured tracker. The repository is a per-call parameter, so one
    tracker instance can file issues in any repository it can see."""
    name = settings.issue_tracker
    try:
        factory = _TRACKER_FACTORIES[name]
    except KeyError as exc:
        choices = ", ".join(sorted(_TRACKER_FACTORIES))
        raise IssueTrackerError(
            f"unknown issue tracker {name!r} (choose from {choices})"
        ) from exc
    return factory(settings)
