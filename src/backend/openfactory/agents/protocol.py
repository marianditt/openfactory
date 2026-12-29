"""The result protocol: one agent's final line, parsed into a typed result."""

from __future__ import annotations

import json
import re

from ..models import (
    DelegateDecision,
    ImplementationReviewFeedback,
    PlanProposal,
    PlanReviewFeedback,
)
from .base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResult,
    AgentResultDone,
    AgentRole,
)

SENTINEL = "OPENFACTORY_RESULT:"
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _missing_closers(body: str) -> str:
    """The closing brackets an incomplete JSON object is missing.

    Deeply nested decisions (a commit decision sits three objects deep) are
    the ones models most often truncate by one brace. Only unclosed
    containers are completed: never a value, never a field, never a guess
    about the decision itself. Strict role validation still has the last
    word on whether the completed line satisfies the contract.
    """
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in body:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]":
            if not stack or stack[-1] != char:
                return ""
            stack.pop()
    if in_string:
        return ""
    return "".join(reversed(stack))


def _decode_object(body: str, *, repair: bool = False) -> dict | None:
    """Decode one JSON object; with `repair`, complete trailing containers."""
    decoder = json.JSONDecoder()
    try:
        value, _ = decoder.raw_decode(body)
    except json.JSONDecodeError:
        if not repair:
            return None
        closers = _missing_closers(body)
        if not closers:
            return None
        try:
            value, _ = decoder.raw_decode(body + closers)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


def _extract_json(text: str) -> dict | None:
    index = text.rfind(SENTINEL)
    if index != -1:
        tail = text[index + len(SENTINEL) :].strip()
        start = tail.find("{")
        if start != -1:
            body = tail[start:]
            value = _decode_object(body)
            if value is not None and "status" in value:
                return value
            # A dropped closing brace (or a trailing sentence after a
            # truncated decision) is structural, not a missing decision:
            # complete the containers and let the typed contract judge it.
            ends = [pos + 1 for pos, char in enumerate(body) if char == "}"][-4:]
            for end in reversed(ends):
                value = _decode_object(body[:end], repair=True)
                if value is not None and "status" in value:
                    return value
            value = _decode_object(body, repair=True)
            if value is not None and "status" in value:
                return value

    for match in reversed(_FENCED_JSON.findall(text)):
        try:
            value = json.loads(match)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "status" in value:
            return value
    return None


def parse_result(text: str, *, agent: AgentRole) -> AgentResult:
    """Parse one agent's `OPENFACTORY_RESULT` line into a typed result.

    The result is one of three shapes — `AgentQuestion`, `AgentFailure`, or
    `AgentDone` — and the `done` payload is validated against
    `AgentResultDone` for this role, using the same Pydantic models the
    graph enforces. An unrecognized status reads as done, whose incomplete
    payload is then corrected once in the role's own session and escalates
    to the human if still unusable, and a failing status without a message
    gets one synthesized so the parse itself can never crash on a malformed
    line. An unshaped role-specific field leaves the payload incomplete, so
    the node that consumes it never routes without content.
    """
    payload = _extract_json(text)

    if payload is None:
        # Prose, not a sentinel line: the working roles degrade gracefully
        # to a summary; the structured roles fail loudly on the incomplete
        # payload this produces.
        summary = text.strip() or "Agent finished"
        return AgentDone(
            agent=agent,
            text=text,
            payload=AgentResultDone(agent=agent, summary=summary),
        )

    status = payload.get("status", "done")
    if status == "question":
        question = payload.get("question")
        if not isinstance(question, str) or not question.strip():
            question = "Could you clarify what you want?"
        return AgentQuestion(agent=agent, question=question.strip(), text=text)
    if status == "error":
        error = payload.get("error")
        if not isinstance(error, str) or not error.strip():
            # The typed result refuses a failing status without a message;
            # never let a malformed line crash the parse itself.
            error = "the agent reported an error without a message"
        return AgentFailure(agent=agent, error=error, text=text)

    # Anything else reads as done, whose payload validation fails loudly
    # downstream at the node that consumes it.
    summary = payload.get("summary")
    changed = payload.get("changed_files") or []
    if not isinstance(changed, list):
        changed = [str(changed)]
    done_data: dict = {
        "agent": agent,
        "summary": summary.strip() if isinstance(summary, str) else None,
        "changed_files": [str(item) for item in changed],
    }
    if agent == AgentRole.ORCHESTRATOR:
        delegate = payload.get("delegate")
        if isinstance(delegate, dict):
            try:
                done_data["delegate"] = DelegateDecision.model_validate(delegate)
            except ValueError:
                pass
    elif agent in (AgentRole.IMPLEMENTATION_REVIEWER, AgentRole.PLAN_REVIEWER):
        approved = payload.get("approved")
        if isinstance(approved, bool):
            done_data["approved"] = approved
        feedback = payload.get("feedback")
        if isinstance(feedback, dict):
            shape = (
                ImplementationReviewFeedback
                if agent == AgentRole.IMPLEMENTATION_REVIEWER
                else PlanReviewFeedback
            )
            try:
                done_data["feedback"] = shape.model_validate(feedback)
            except ValueError:
                pass
    elif agent == AgentRole.PLANNER:
        try:
            done_data["proposal"] = PlanProposal.model_validate(
                {
                    "goal_title": payload.get("goal_title"),
                    "plan": payload.get("plan"),
                    "items": payload.get("items"),
                }
            )
        except ValueError:
            pass
    return AgentDone(
        agent=agent, text=text, payload=AgentResultDone.model_validate(done_data)
    )
