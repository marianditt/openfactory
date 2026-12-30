"""The fixed structure of the issues a plan files.

A `PlanItem` carries only a title and a contribution, so the planner writes the
acceptance criteria and dependencies into the contribution by convention: the
scope text, a line ``Acceptance criteria:`` followed by a bullet list, and one
``Depends on "<title>"`` line per dependency. This module reads that convention
and renders the issue body the tracker receives and the plan reviewer judges.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass

from .models import PlanItem, PlanProposal

_CRITERIA_HEADER = re.compile(r"^\s*(\*\*)?acceptance criteria:(\*\*)?\s*$", re.IGNORECASE)
_BULLET = re.compile(r"^\s*([-*+]|\d+[.)])\s+\S")
_DEPENDENCY = re.compile(r'^\s*(?:[-*+]\s+)?depends on "(.+)"\.?\s*$', re.IGNORECASE)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_TOP_HEADING = re.compile(r"^ {0,3}#{1,2}(?=\s|$)")
_SETEXT_RULE = re.compile(r"^ {0,3}(=+|-+)\s*$")
_NOT_PARAGRAPH = re.compile(r"^\s*([-*+>#|]|\d+[.)])")


@dataclass
class Contribution:
    scope: str
    criteria: str
    dependencies: list[str]


def _continues_criteria(line: str, criteria: list[str]) -> bool:
    """A bullet, a blank line, or an indented continuation of a bullet."""
    if _BULLET.match(line) or not line.strip():
        return True
    return bool(criteria) and line[0].isspace()


def parse_contribution(text: str) -> Contribution:
    """Split a contribution into scope, acceptance criteria, and dependencies."""
    scope: list[str] = []
    criteria: list[str] = []
    dependencies: list[str] = []
    in_criteria = False
    for line in text.strip().splitlines():
        if dependency := _DEPENDENCY.match(line):
            dependencies.append(dependency.group(1))
        elif _CRITERIA_HEADER.match(line):
            in_criteria = True
        elif in_criteria and _continues_criteria(line, criteria):
            if line.strip():
                criteria.append(line.rstrip())
        else:
            in_criteria = False
            scope.append(line)
    return Contribution(
        scope="\n".join(scope).strip(),
        criteria=textwrap.dedent("\n".join(criteria)),
        dependencies=dependencies,
    )


def has_acceptance_criteria(item: PlanItem) -> bool:
    return bool(parse_contribution(item.contribution).criteria)


def _closes_fence(line: str, fence: str) -> bool:
    marker = _FENCE.match(line)
    return bool(
        marker and marker.group(1).startswith(fence) and line.strip() == marker.group(1)
    )


def _underlines_paragraph(line: str, above: list[str]) -> bool:
    """Whether `line` is a setext rule turning the line above into a heading."""
    if not _SETEXT_RULE.match(line) or not above or not above[-1].strip():
        return False
    return not _NOT_PARAGRAPH.match(above[-1]) and not _FENCE.match(above[-1])


def _nested(markdown: str) -> str:
    """Planner markdown that cannot break out of its section.

    Level-1 and level-2 headings move to level 3, and an unclosed code fence is
    closed, so the body keeps exactly the factory's own level-2 headings.
    """
    lines: list[str] = []
    fence: str | None = None
    for line in markdown.strip().splitlines():
        if fence is not None:
            lines.append(line)
            if _closes_fence(line, fence):
                fence = None
        elif marker := _FENCE.match(line):
            fence = marker.group(1)
            lines.append(line)
        elif _underlines_paragraph(line, lines):
            lines[-1] = f"### {lines[-1].strip()}"
        else:
            lines.append(_TOP_HEADING.sub("###", line))
    if fence is not None:
        lines.append(fence)
    return "\n".join(lines)


def issue_body(
    proposal: PlanProposal, step: int, item: PlanItem, remark: str | None = None
) -> str:
    """The tracker body of the issue that delivers `step` (1-based) of the plan.

    `remark` is what the human added when confirming the plan.
    """
    contribution = parse_contribution(item.contribution)
    others = [
        other.title.strip()
        for index, other in enumerate(proposal.items, start=1)
        if index != step
    ]
    parts = [
        "## Plan",
        f"**Goal:** {proposal.goal_title.strip()}",
        _nested(proposal.plan),
        "## Scope",
        f"This issue delivers step {step} of the plan and is done when its "
        "acceptance criteria are met.",
    ]
    if contribution.scope:
        parts.append(_nested(contribution.scope))
    parts.append("Acceptance criteria:")
    parts.append(_nested(contribution.criteria) if contribution.criteria else "None stated.")
    if remark:
        parts.append("## Remark")
        parts.append(
            "The human added this when confirming the plan. Where it differs from the "
            "rest of this issue, it wins."
        )
        parts.append(_nested(remark))
    parts.append("## Out of scope")
    if others:
        parts.append(
            "All other parts of the plan are out of scope. Each of these is delivered "
            "by a separate ticket:"
        )
        parts.append("\n".join(f"- {title}" for title in others))
    else:
        parts.append("The plan has no other parts.")
    parts.append("## Dependencies")
    if contribution.dependencies:
        parts.append(
            "\n".join(f'- Depends on "{title}"' for title in contribution.dependencies)
        )
    else:
        parts.append("This issue has no dependencies.")
    parts.append("_Drafted by OpenFactory._")
    return "\n\n".join(parts)
