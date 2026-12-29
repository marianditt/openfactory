"""The result protocol: one agent's final line, parsed into a typed result."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

from pydantic import BaseModel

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
    chars = iter(body)
    for char in chars:
        if char == '"':
            if not _skip_string(chars):
                return ""
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]" and (not stack or stack.pop() != char):
            return ""
    return "".join(reversed(stack))


def _skip_string(chars: Iterator[str]) -> bool:
    """Consume a JSON string past its closing quote; False when it has none."""
    for char in chars:
        if char == "\\":
            next(chars, None)
        elif char == '"':
            return True
    return False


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
    value = _sentinel_object(text)
    return _fenced_object(text) if value is None else value


def _status_object(body: str, *, repair: bool = False) -> dict | None:
    """The object `body` starts with, when it names a status."""
    value = _decode_object(body, repair=repair)
    return value if value is not None and "status" in value else None


def _sentinel_object(text: str) -> dict | None:
    """The result object after the last sentinel."""
    index = text.rfind(SENTINEL)
    if index == -1:
        return None
    tail = text[index + len(SENTINEL) :].strip()
    start = tail.find("{")
    if start == -1:
        return None
    body = tail[start:]
    value = _status_object(body)
    if value is not None:
        return value
    # A dropped closing brace (or a trailing sentence after a truncated
    # decision) is structural, not a missing decision: complete the
    # containers and let the typed contract judge it.
    ends = [pos + 1 for pos, char in enumerate(body) if char == "}"][-4:]
    for candidate in [*(body[:end] for end in reversed(ends)), body]:
        value = _status_object(candidate, repair=True)
        if value is not None:
            return value
    return None


def _fenced_object(text: str) -> dict | None:
    """The last fenced JSON block that names a status."""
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
        return _question(payload, agent, text)
    if status == "error":
        return _error(payload, agent, text)
    # Anything else reads as done, whose payload validation fails loudly
    # downstream at the node that consumes it.
    done_data = {**_common_fields(payload, agent), **_role_fields(payload, agent)}
    return AgentDone(
        agent=agent, text=text, payload=AgentResultDone.model_validate(done_data)
    )


def _question(payload: dict, agent: AgentRole, text: str) -> AgentQuestion:
    question = payload.get("question")
    if not isinstance(question, str) or not question.strip():
        question = "Could you clarify what you want?"
    return AgentQuestion(agent=agent, question=question.strip(), text=text)


def _error(payload: dict, agent: AgentRole, text: str) -> AgentFailure:
    error = payload.get("error")
    if not isinstance(error, str) or not error.strip():
        # The typed result refuses a failing status without a message;
        # never let a malformed line crash the parse itself.
        error = "the agent reported an error without a message"
    return AgentFailure(agent=agent, error=error, text=text)


def _common_fields(payload: dict, agent: AgentRole) -> dict:
    summary = payload.get("summary")
    changed = payload.get("changed_files") or []
    if not isinstance(changed, list):
        changed = [str(changed)]
    return {
        "agent": agent,
        "summary": summary.strip() if isinstance(summary, str) else None,
        "changed_files": [str(item) for item in changed],
    }


def _role_fields(payload: dict, agent: AgentRole) -> dict:
    """The done fields only this role reports; an unshaped one is left out."""
    if agent == AgentRole.ORCHESTRATOR:
        return _shaped("delegate", DelegateDecision, payload.get("delegate"))
    if agent == AgentRole.IMPLEMENTATION_REVIEWER:
        return _verdict_fields(payload, ImplementationReviewFeedback)
    if agent == AgentRole.PLAN_REVIEWER:
        return _verdict_fields(payload, PlanReviewFeedback)
    if agent == AgentRole.PLANNER:
        proposal = {key: payload.get(key) for key in ("goal_title", "plan", "items")}
        return _shaped("proposal", PlanProposal, proposal)
    return {}


def _verdict_fields(
    payload: dict, shape: type[ImplementationReviewFeedback | PlanReviewFeedback]
) -> dict:
    approved = payload.get("approved")
    verdict = {"approved": approved} if isinstance(approved, bool) else {}
    return {**verdict, **_shaped("feedback", shape, payload.get("feedback"))}


def _shaped(key: str, model: type[BaseModel], value: object) -> dict:
    """`{key: model}` when the value satisfies the model, else nothing."""
    try:
        return {key: model.model_validate(value)}
    except ValueError:
        return {}
