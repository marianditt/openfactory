"""What the workflows ask the human, and what the human answers.

A question of the factory is a `question` in the folder of the step that asks,
and every answer is an `answer` there. A step that asks pauses the run and runs
again from its beginning with the answer, so the question is stored only once.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

from langgraph.types import interrupt

from ..agents.base import Blocked
from ..messages import Answer, Question, asked_text, read_message
from ..models import GATE_CANCEL, GATE_CONTINUE, IMPLEMENT_AGENTS, PLAN_AGENTS, utcnow
from ..steps import StepFolders
from ..store import Store
from .escalation import EscalationCase
from .nodes import RunCancelled
from .state import RunState


@dataclass
class Asking:
    """A question of the factory."""

    topic: str
    question: str
    reason: str
    # What the cockpit needs beside the question.
    payload: dict
    # What each choice does; without any the human answers in their own words.
    choices: dict[str, str] = field(default_factory=dict)
    retry_at: datetime | None = None


def ask(steps: StepFolders, run_id: str, asking: Asking) -> tuple[str, Answer]:
    """Ask the human and wait: the answer's file, and the answer."""
    file = steps.ask(
        run_id,
        Question.model_validate(
            {
                "type": "question",
                "step": steps.number(run_id),
                "from": "factory",
                "time": utcnow(),
                "topic": asking.topic,
                "text": asking.question,
                "reason": asking.reason,
                "options": [
                    {"choice": choice, "effect": effect}
                    for choice, effect in asking.choices.items()
                ],
                "recommendation": None,
                "retry_at": asking.retry_at,
            }
        ),
    )
    asked = steps.message(run_id, file)
    assert isinstance(asked, Question)
    payload = {**asking.payload, "question": asked_text(asked)}
    if asking.choices:
        payload["choices"] = list(asking.choices)
    return hear(steps, run_id, asked, payload)


def hear(
    steps: StepFolders, run_id: str, question: Question, payload: dict
) -> tuple[str, Answer]:
    """Wait for the human's answer to a question that is stored already."""
    answer = read_message(
        json.dumps(
            {
                "type": "answer",
                "from": "human",
                "question_step": question.step,
                # The runner resumes with the fields that are the human's.
                **interrupt(payload),
                "step": steps.number(run_id),
                "time": utcnow().isoformat(),
            }
        )
    )
    assert isinstance(answer, Answer)
    return steps.put(run_id, answer), answer


def waits(state: RunState) -> bool:
    """The human comes first: an agent asked them, or no account can run it."""
    return bool(state.get("question") or state.get("blocked"))


def heard(state: RunState, file: str, answer: Answer) -> RunState:
    """An answer waits for the next agent that decides something, if it says anything.

    A choice alone is for the workflow. Several answers can come together when
    no agent runs between them.
    """
    waiting = state.get("answers") or []
    return {"answers": [*waiting, file] if answer.text else waiting}


async def decide(
    store: Store, emit, run_id: str, case: EscalationCase, payload: dict
) -> tuple[str, Answer]:
    """Park the run on an escalation: the human goes on with it or cancels it."""
    origin = str(case.origin)
    await emit(
        run_id,
        "phase.started",
        "Waiting for a decision",
        {"phase": "escalation", "origin": origin},
    )
    asking = Asking(case.topic, case.question, case.reason, payload, case.choices)
    file, answer = ask(store.steps, run_id, asking)
    if answer.choice == GATE_CANCEL:
        raise RunCancelled(f"cancelled by user at the {origin} escalation: {case.cancel_detail}")
    await emit(
        run_id,
        "phase.finished",
        "Continuing",
        {"phase": "escalation", "decision": answer.choice, "origin": origin},
    )
    return file, answer


async def wait_until_unblocked(store: Store, state: RunState, blocked: Blocked) -> RunState:
    """Park the run until the user continues it; the round then repeats."""
    run_id = state["run_id"]
    file, answer = ask(
        store.steps,
        run_id,
        Asking(
            topic="account",
            question="Continue now, or cancel the run?",
            reason=blocked.reason,
            choices={
                GATE_CONTINUE: "The interrupted round starts again.",
                GATE_CANCEL: "The run ends.",
            },
            retry_at=blocked.retry_at,
            payload={
                "kind": "blocked",
                # Whom an @ in the answer can name.
                "agents": PLAN_AGENTS if state["question_agent"] in PLAN_AGENTS else IMPLEMENT_AGENTS,
                "title": "Waiting for an AI account",
                "agent": state["question_agent"],
                "retry_at": blocked.retry_at.isoformat() if blocked.retry_at else None,
                "destructive": [GATE_CANCEL],
            },
        ),
    )
    if answer.choice == GATE_CANCEL:
        await store.request_cancel(run_id)
        raise RunCancelled("cancelled by user while waiting for an AI account")
    return heard(state, file, answer)
