"""The fixed structure of the issues a plan files.

This module renders one task of a plan as the issue body the tracker receives
and the plan reviewer judges. The planner writes the content; the sections are
always the factory's.
"""

from __future__ import annotations

import re

from .mentions import quoted
from .messages import Plan

_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_TOP_HEADING = re.compile(r"^ {0,3}#{1,2}(?=\s|$)")
_SETEXT_RULE = re.compile(r"^ {0,3}(=+|-+)\s*$")
_NOT_PARAGRAPH = re.compile(r"^\s*([-*+>#|]|\d+[.)])")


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


def _bullet(lines: list[str]) -> str:
    """One list entry; its further lines stay inside it."""
    return "- " + "\n  ".join(lines)


def issue_body(plan: Plan, index: int, remark: str | None = None) -> str:
    """The tracker body of the issue for the plan's task at `index`.

    `remark` is what the human added when confirming the plan.
    """
    task = plan.tasks[index]
    others = [other.goal for other in plan.tasks if other is not task]
    parts = [
        "## Plan",
        f"**Goal:** {plan.goal}",
        _nested("\n".join(plan.outline)),
        "## Scope",
        f"This issue delivers step {index + 1} of the plan and is done when its "
        "acceptance criteria are met.",
    ]
    if task.context:
        parts.append(_nested("\n".join(task.context)))
    parts.append("Acceptance criteria:")
    parts.append(_nested("\n".join(_bullet(criterion) for criterion in task.requirements)))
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
        parts.append("\n".join(f"- {goal}" for goal in others))
    else:
        parts.append("The plan has no other parts.")
    parts.append("## Dependencies")
    if task.depends_on:
        parts.append("\n".join(f'- Depends on "{goal}"' for goal in task.depends_on))
    else:
        parts.append("This issue has no dependencies.")
    parts.append("_Drafted by OpenFactory._")
    return quoted("\n\n".join(parts))
