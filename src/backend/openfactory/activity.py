"""What happened while a step ran, as one line of JSON per entry (ADR 0052).

The messages say what came out of a step. The activity says how: what an agent
thought and which tools it used, what the factory did, and when the step waited
for the human. It is never read as a result.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from .models import utcnow

Kind = Literal[
    # An agent.
    "thought", "message", "tool_call", "tool_result", "usage",
    # The factory, and what a program printed.
    "action", "output",
    # The human.
    "asked", "answered",
    "error",
]  # fmt: skip


class Activity(BaseModel):
    """One entry; a field without a value is left out of its line."""

    time: datetime = Field(default_factory=utcnow)
    kind: Kind
    text: str = ""
    # The attempt of the agent it belongs to.
    attempt: int | None = None
    # A tool call, and its result under the same `call`.
    call: str | None = None
    tool: str | None = None
    input: dict | None = None
    failed: bool = False

    def line(self) -> str:
        """`time` and `kind` always; the rest when it says something."""
        said = {"time": self.time, **self.model_dump(exclude_defaults=True)}
        return self.model_dump_json(include=set(said)) + "\n"


def read_activity(lines: str) -> list[Activity]:
    """The entries of these lines; one that was cut off by a crash is skipped."""
    found = []
    for line in lines.split("\n"):
        try:
            found.append(Activity.model_validate_json(line))
        except ValidationError:
            continue
    return found
