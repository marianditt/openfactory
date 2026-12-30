"""Whom the human's words are for, when they name an agent with an @.

`@tester` in an answer is for the tester. Without a name, an answer is for the
next agent that decides something. A name changes nothing about who may read
what: the tester and the implementer still get the human's words through the
orchestrator's task, and until then their mention stays open. What is open
follows from the steps of the run alone.
"""

from __future__ import annotations

import re

from .messages import Answer, Task
from .models import AgentRole
from .steps import StepFolders

# Its results and tasks come from the orchestrator alone.
DELEGATES = (AgentRole.TESTER, AgentRole.IMPLEMENTER)
# An e-mail address or a path is no mention, and neither is quoted text.
_MENTION = re.compile(r"(?<![\w`./@-])@([a-z]+(?:[_-][a-z]+)*)(?![\w-])", re.IGNORECASE)


def _role(name: str) -> AgentRole | None:
    given = name.lower().replace("-", "_")
    return AgentRole(given) if given in list(AgentRole) else None


def mentioned(answer: Answer) -> set[AgentRole]:
    """The agents that an answer names; an unknown name is only text."""
    named = {_role(name) for name in _MENTION.findall("\n".join(answer.text))}
    return {role for role in named if role}


def quoted(text: str) -> str:
    """The text for GitHub, where the bare name would notify a stranger."""
    return _MENTION.sub(lambda found: f"`{found[0]}`" if _role(found[1]) else found[0], text)


def open_mentions(steps: StepFolders, run_id: str, *roles: AgentRole) -> list[str]:
    """The files of the answers that name one of these agents and have not reached it."""
    return [
        file
        for file in steps.answers(run_id)
        for answer in [steps.message(run_id, file)]
        if isinstance(answer, Answer)
        and any(
            role in mentioned(answer) and not _reached(steps, run_id, file, role) for role in roles
        )
    ]


def _reached(steps: StepFolders, run_id: str, file: str, role: AgentRole) -> bool:
    if role not in DELEGATES:
        return bool(steps.finished_with(run_id, role.phase, file))
    tasks = [
        message
        for message in steps.finished_with(run_id, AgentRole.ORCHESTRATOR.phase, file)
        if isinstance(message, Task)
    ]
    return any(task.to == role for task in tasks)
