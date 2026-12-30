"""The tools with which agents hand in what came out of their step.

Each tool stands for one message type (`messages`). Its input format is made
from that type, without what the factory writes itself: the header, the ids of
problems, and everything it derives, such as the changed files. The program
beside the agent refuses a wrong call at once and names the field; `complete`
then builds the message and checks it as a whole.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from ..layout import LayoutError, parse_layout
from ..messages import (
    CodeProblem,
    Commit,
    ConflictProblem,
    Finding,
    InvalidMessage,
    Message,
    Plan,
    QualityProblem,
    Question,
    RemarkProblem,
    Result,
    Task,
    read_message,
)
from ..models import AgentRole, utcnow
from ..views import role_view
from .base import AgentSend


@dataclass(frozen=True)
class MessageTool:
    name: str
    description: str
    type: type[Task | Question | Result | Plan | Commit]
    # What the agent writes; it has to give every one of these fields.
    fields: tuple[str, ...]
    # What the factory writes in its place.
    fixed: dict = field(default_factory=dict)
    # Who the agent's remarks can be for. With one receiver it does not say.
    receivers: tuple[str, ...] = ()
    # The statuses the agent chooses from, when it judges somebody's work.
    verdicts: tuple[str, ...] = ()

    def schema(self) -> dict:
        """The JSON schema of the tool's input, without references."""
        whole = self.type.model_json_schema()
        shapes = whole.get("$defs", {})
        properties = {name: _plain(whole["properties"][name], shapes) for name in self.fields}
        if "problems" in properties:
            properties["problems"] = self._problems()
        if self.verdicts:
            properties["status"] = {
                "enum": list(self.verdicts),
                "description": "ok: approved, with no problems. failed: rejected, with at least one.",
            }
        if "to" in properties:
            # Only the human's task names nobody.
            properties["to"] = {"enum": ["tester", "implementer"]}
        if "requirements" in properties:
            properties["requirements"]["minItems"] = 1
        return _object(properties)

    def _problems(self) -> dict:
        if self.type is Task:
            return {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "The ids of the quality, code, and conflict problems to fix, such as 12.3, or an "
                    "empty list. The factory copies each problem completely into the task."
                ),
            }
        return {
            "type": "array",
            "items": self._remark(),
            "description": "What is wrong and has to change; an empty list when nothing is.",
        }

    def _remark(self) -> dict:
        properties = {
            name: _plain(schema, {})
            for name, schema in RemarkProblem.model_json_schema()["properties"].items()
            if name not in ("kind", "id")
        }
        if len(self.receivers) == 1:
            del properties["for"]
        else:
            properties["for"]["enum"] = list(self.receivers)
        return _object(properties)

    def content(self, given: dict, request: AgentSend) -> dict:
        """The message without its header."""
        content = {**given, **self.fixed}
        problems = given.get("problems")
        if self.type is Task:
            asked = request.open_question
            answers = asked is not None and asked.from_ == given.get("to")
            content["answers"] = asked.step if answers else None
            if isinstance(problems, list) and problems:
                content["problems"] = _copied(problems, given.get("to"), request)
        elif "problems" in self.fields and isinstance(problems, list):
            content["problems"] = [
                self._completed(remark, f"{request.step}.{number}")
                for number, remark in enumerate(problems, start=1)
            ]
        return content

    def _completed(self, remark: object, number: str) -> object:
        if not isinstance(remark, dict):
            return remark  # the check of the message says what is wrong
        receiver = {"for": self.receivers[0]} if len(self.receivers) == 1 else {}
        return {**remark, **receiver, "kind": "remark", "id": number}


def _factory_findings(request: AgentSend) -> dict[str, Finding]:
    """The problems the factory itself found, by their ids."""
    return {
        problem.id: problem
        for message in request.received.values()
        if isinstance(message, Result) and message.from_ == "factory"
        for problem in message.problems
        if isinstance(problem, QualityProblem | CodeProblem | ConflictProblem)
    }


def _copied(ids: list, receiver: object, request: AgentSend) -> list[dict]:
    """The problems with these ids, as the factory found them.

    The factory's own findings alone are facts that can be passed on as they
    are. Everything else could tell a delegate what it must not know, and so
    could a problem in a file outside its view.
    """
    known = _factory_findings(request)
    try:
        view = role_view(str(receiver), parse_layout(request.workspace))
    except LayoutError as exc:
        # Nobody's view is known until the manifest is repaired, by a task without ids.
        raise InvalidMessage([f"problems: {exc}"]) from exc
    errors = []
    for index, given in enumerate(ids):
        problem = known.get(str(given))
        if problem is None:
            errors.append(
                f"problems[{index}]: {given!r} is not the id of a quality, code, or conflict problem "
                "in a result of this step"
            )
        elif not view.owns(problem.file):
            errors.append(f"problems[{index}]: {problem.file} is not in the {receiver}'s view")
    if errors:
        raise InvalidMessage(errors)
    return [known[given].model_dump(mode="json", by_alias=True) for given in dict.fromkeys(ids)]


def _object(properties: dict) -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": list(properties),
        "properties": properties,
    }


def _plain(schema: object, shapes: dict) -> object:
    """A schema with every shape written where it is used, and no titles.

    Not every model provider understands references.
    """
    if isinstance(schema, list):
        return [_plain(item, shapes) for item in schema]
    if not isinstance(schema, dict):
        return schema
    if reference := schema.get("$ref"):
        return _plain(shapes[reference.rsplit("/", 1)[-1]], shapes)
    plain = {
        key: _plain(value, shapes)
        for key, value in schema.items()
        if not (key == "title" and isinstance(value, str))
    }
    if isinstance(schema.get("properties"), dict):
        plain["properties"] = {
            name: _plain(value, shapes) for name, value in schema["properties"].items()
        }
    return plain


_NO_FACTS = {"changes": [], "commands": [], "references": []}
_NOBODY_WAITS = {"topic": "clarification", "retry_at": None}

_ASK_THE_HUMAN = MessageTool(
    name="ask",
    description="Ask the human one question. This ends your step; the answer comes with the next one.",
    type=Question,
    fields=("text", "reason", "options", "recommendation"),
    fixed=_NOBODY_WAITS,
)
_ASK_THE_ORCHESTRATOR = MessageTool(
    name="ask",
    description=(
        "Ask the orchestrator for everything your task is missing. This ends your step; "
        "the answer comes with your next task."
    ),
    type=Question,
    fields=("text", "reason"),
    fixed={**_NOBODY_WAITS, "options": [], "recommendation": None},
)


def _delegate(did: str) -> tuple[MessageTool, ...]:
    return (
        MessageTool(
            name="send_result",
            description=f"Hand in your finished step: {did} This ends your step.",
            type=Result,
            fields=("summary", "problems"),
            fixed={"status": "ok", **_NO_FACTS},
            receivers=(AgentRole.ORCHESTRATOR,),
        ),
        _ASK_THE_ORCHESTRATOR,
    )


def _reviewer(judged: str, *receivers: str) -> tuple[MessageTool, ...]:
    return (
        MessageTool(
            name="send_result",
            description=f"Hand in your verdict on {judged}. This ends your step.",
            type=Result,
            fields=("status", "summary", "problems"),
            fixed=_NO_FACTS,
            receivers=receivers,
            verdicts=("ok", "failed"),
        ),
        _ASK_THE_HUMAN,
    )


MESSAGE_TOOLS: dict[AgentRole, tuple[MessageTool, ...]] = {
    AgentRole.ORCHESTRATOR: (
        MessageTool(
            name="send_task",
            description="Give the tester or the implementer its next task. This ends your step.",
            type=Task,
            fields=("to", "goal", "context", "requirements", "interfaces", "problems"),
        ),
        MessageTool(
            name="send_commit",
            description=(
                "Have the finished work committed, checked, and proposed as a pull request. "
                "This ends your step."
            ),
            type=Commit,
            fields=("message", "version", "title", "description"),
        ),
        _ASK_THE_HUMAN,
    ),
    AgentRole.TESTER: _delegate(
        "what the tests cover, what they leave out, and as problems what you only suspect."
    ),
    AgentRole.IMPLEMENTER: _delegate(
        "what changed, what is left, and as problems what you only suspect."
    ),
    AgentRole.IMPLEMENTATION_REVIEWER: _reviewer(
        "the change", AgentRole.TESTER, AgentRole.IMPLEMENTER
    ),
    AgentRole.PLANNER: (
        MessageTool(
            name="send_plan",
            description="Hand in the complete plan. This ends your step.",
            type=Plan,
            fields=("goal", "outline", "tasks"),
        ),
        _ASK_THE_HUMAN,
    ),
    AgentRole.PLAN_REVIEWER: _reviewer("the plan", AgentRole.PLANNER),
}


def complete(role: AgentRole, name: str, given: dict, request: AgentSend) -> Message:
    """The message an agent handed in for `request`; `InvalidMessage` when it is not valid."""
    tools = {tool.name: tool for tool in MESSAGE_TOOLS[role]}
    if name not in tools:
        raise InvalidMessage([f"tool: must be one of {', '.join(tools)}"])
    tool = tools[name]
    content = tool.content(given, request)
    header = {"type": tool.type.model_fields["type"].annotation.__args__[0], "step": request.step}
    header |= {"from": str(role), "time": utcnow().isoformat()}
    message = read_message(json.dumps({**content, **header}))
    if isinstance(message, Result):
        _check_result(tool, message)
    return message


def _check_result(tool: MessageTool, result: Result) -> None:
    if tool.verdicts and result.status not in tool.verdicts:
        raise InvalidMessage([f"status: must be one of {', '.join(tool.verdicts)}"])
    if tool.verdicts and result.status == "ok" and result.problems:
        raise InvalidMessage(["problems: an approval has none; reject with the status failed"])
    for index, problem in enumerate(result.problems):
        if isinstance(problem, RemarkProblem) and problem.for_ not in tool.receivers:
            raise InvalidMessage(
                [f"problems[{index}].for: must be one of {', '.join(tool.receivers)}"]
            )

