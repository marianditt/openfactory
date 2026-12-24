"""Deterministic in-process issue tracker for the test factory.

Exercises the same ``IssueTracker`` protocol as the GitHub connector —
``create_issue`` returning a ``CreatedIssue`` — without network or
credentials. Production code never imports it; constructing it requires
``Settings.testing``.
"""

from __future__ import annotations

import asyncio
from typing import ClassVar

from ..config import Settings
from ..connectors.issues import CreatedIssue, IssueTrackerError


class FakeIssueTracker:
    """Files issues into a deterministic in-memory list.

    One instance per ``get_issue_tracker`` call, so the filed issues are
    recorded on the class: any instance observes the full filing history,
    and tests can clear it between cases. Titles listed in ``fail_titles``
    are rejected — the hook for partial-failure tests.
    """

    name = "fake"

    filed: ClassVar[list[dict]] = []
    fail_titles: ClassVar[set[str]] = set()
    warning_titles: ClassVar[set[str]] = set()

    def __init__(self, settings: Settings) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeIssueTracker belongs to the test factory; set "
                "Settings(testing=True) in tests instead of production configuration."
            )
        self.settings = settings

    async def create_issue(
        self,
        repo_ref: str | None,
        *,
        title: str,
        body: str,
        label: str | None = None,
    ) -> CreatedIssue:
        await asyncio.sleep(0.05)
        if title in FakeIssueTracker.fail_titles:
            raise IssueTrackerError(f"the tracker rejected {title!r} (injected failure)")
        FakeIssueTracker.filed.append(
            {
                "repo": repo_ref,
                "title": title,
                "body": body,
                "label": label,
            }
        )
        number = 1000 + len(FakeIssueTracker.filed)
        warning = (
            f"injected label warning for {title!r}"
            if title in FakeIssueTracker.warning_titles
            else None
        )
        return CreatedIssue(
            number=number,
            url=f"https://example.test/issues/{number}",
            title=title,
            label=label,
            label_warning=warning,
        )
