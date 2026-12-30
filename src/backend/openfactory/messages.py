"""The messages that agents, the factory, and the human pass to each other.

There are six types (ADR 0047), each with one fixed set of fields. A message is
one JSON object in one file. Nothing is optional: a field without a value is
`null` or an empty list, an unknown field is refused, and an error names the
field. `docs/messages.md` describes every field with an example.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from .agents.base import AgentRole
from .gate_reports import LINE_LENGTH, to_lines
from .models import TestCounts


def _as_lines(value: object) -> object:
    """Text of any length, given as one string or as lines, in one stored form."""
    if isinstance(value, str):
        return to_lines(value) if value.strip() else []
    if isinstance(value, list) and all(isinstance(line, str) for line in value):
        return [part for line in value for part in to_lines(line)]
    return value


def _not_blank(lines: list[str]) -> list[str]:
    if not any(line.strip() for line in lines):
        raise ValueError("must not be blank")
    return lines


def _one_line(value: str) -> str:
    if not value.strip() or "\n" in value or "\r" in value or len(value) > LINE_LENGTH:
        raise ValueError(f"must be one line of text with at most {LINE_LENGTH} characters")
    return value


def _problem_id(value: str) -> str:
    if not re.fullmatch(r"[1-9]\d*\.[1-9]\d*", value):
        raise ValueError('must be a step and a number, such as "12.3"')
    return value


def _sender(value: str) -> str:
    known = ("factory", *AgentRole)
    if value not in known:
        raise ValueError(f"must be one of {', '.join(known)}")
    return value


# One short line, such as a name, a path, or a title.
Line = Annotated[str, AfterValidator(_one_line)]
# Text of any length, stored as a list of lines; `[]` when there is none.
OptionalText = Annotated[list[str], BeforeValidator(_as_lines)]
Text = Annotated[list[str], BeforeValidator(_as_lines), AfterValidator(_not_blank)]
# "12.3" is the third problem of step 12.
ProblemId = Annotated[str, AfterValidator(_problem_id)]
LineNumber = Annotated[int, Field(ge=1)]
StepNumber = Annotated[int, Field(ge=1)]
# The factory itself, or the agent that wrote the message.
Sender = Annotated[str, AfterValidator(_sender)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


# ── problems ────────────────────────────────────────────────────────────────


class QualityProblem(_Strict):
    """Code that exceeds a limit of the quality gate."""

    kind: Literal["quality"]
    id: ProblemId
    metric: Line
    measured: int
    limit: int
    file: Line
    line: LineNumber
    source: Text
    fix: Text
    # Recognizes the same code in a later run, wherever its lines stand.
    fingerprint: Line


class ConflictProblem(_Strict):
    """A file that a rebase could not merge."""

    kind: Literal["conflict"]
    id: ProblemId
    file: Line
    message: Text


class RemarkProblem(_Strict):
    """What an agent objects to, or a defect it suspects."""

    kind: Literal["remark"]
    id: ProblemId
    # Who has to act on it.
    for_: Literal["orchestrator", "tester", "implementer", "planner"] = Field(alias="for")
    file: Line | None
    line: LineNumber | None
    problem: Text
    expected: Text


class ViolationProblem(_Strict):
    """A rule that an agent broke, as the factory found it."""

    kind: Literal["violation"]
    id: ProblemId
    rule: Literal["outside_view", "invalid_result", "commit_during_conflict"]
    file: Line | None
    message: Text


Problem = Annotated[
    QualityProblem | ConflictProblem | RemarkProblem | ViolationProblem,
    Field(discriminator="kind"),
]


# ── parts of messages ───────────────────────────────────────────────────────


class Interface(_Strict):
    """Something the tests use and the source provides."""

    name: Line
    # The exact import, or where to find it.
    location: Line
    # Every parameter, the types with their fields, the result, and the errors.
    signature: Text
    # What it needs around it, such as a provider or a request it sends.
    needs: OptionalText


class PlannedTask(_Strict):
    """One step of a plan, which becomes one issue."""

    goal: Line
    context: OptionalText
    requirements: list[Text] = Field(min_length=1)
    # The goals of the tasks that have to be done before.
    depends_on: list[Line]


class Option(_Strict):
    choice: Line
    effect: Line


class AcceptedProblem(_Strict):
    """A quality problem the human lets pass."""

    id: ProblemId
    reason: Text
    expires_on: date | None


class Change(_Strict):
    path: Line
    change: Literal["added", "modified", "deleted"]


class Command(_Strict):
    """A command and how it ended.

    It succeeded only with exit code 0. Without an exit code it was stopped, or
    never ran when `seconds` is missing, too.
    """

    name: Line
    command: Line
    exit_code: int | None
    seconds: float | None = Field(ge=0)
    # Its complete output, as a file beside the message.
    output_file: Line | None
    # What its tests found, as a JUnit file beside the message.
    results_file: Line | None
    tests: TestCounts | None

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0


class Reference(_Strict):
    """Something in Git or on GitHub that a step made or used."""

    kind: Literal["base", "branch", "commit", "pull_request", "issue"]
    value: Line
    url: Line | None
    state: Literal["open", "merged", "closed"] | None

    @model_validator(mode="after")
    def _only_a_pull_request_has_a_state(self) -> Reference:
        if (self.state is not None) != (self.kind == "pull_request"):
            raise ValueError("a pull_request has a state, and nothing else does")
        return self


# ── the six types ───────────────────────────────────────────────────────────


class _Message(_Strict):
    """What the factory writes at the top of every message."""

    type: str
    # The step that wrote it; 0 is the human's order that starts the run.
    step: int = Field(ge=0)
    from_: str = Field(alias="from")
    time: AwareDatetime


class Task(_Message):
    """What somebody has to do."""

    type: Literal["task"]
    from_: Literal["human", "orchestrator"] = Field(alias="from")
    # The orchestrator chooses who works on it; the human does not.
    to: Literal["tester", "implementer"] | None
    goal: Line
    context: OptionalText
    requirements: list[Text]
    interfaces: list[Interface]
    problems: list[Problem]
    # The step whose question this task answers.
    answers: StepNumber | None

    @model_validator(mode="after")
    def _complete_for_an_agent(self) -> Task:
        if (self.to is None) != (self.from_ == "human"):
            raise ValueError("to: a task from the orchestrator names one, a human's does not")
        if self.from_ == "orchestrator" and not self.requirements:
            raise ValueError("requirements: a task from the orchestrator needs at least one")
        return self


class Question(_Message):
    """What somebody needs to know or have decided before the run goes on."""

    type: Literal["question"]
    from_: Sender = Field(alias="from")
    topic: Literal[
        "clarification",
        "limit_reached",
        "violation",
        "unavailable",
        "account",
        "plan",
        "pull_request",
    ]
    text: Text
    reason: Text
    options: list[Option]
    recommendation: Line | None
    # When it can go on by itself, if that is known.
    retry_at: AwareDatetime | None

    @model_validator(mode="after")
    def _recommends_an_option(self) -> Question:
        choices = [option.choice for option in self.options]
        _refuse_repeated("options", choices)
        if self.recommendation is not None and self.recommendation not in choices:
            raise ValueError("recommendation: must be one of the options' choices")
        return self


class Answer(_Message):
    """What the human decided, said, or both."""

    type: Literal["answer"]
    from_: Literal["human"] = Field(alias="from")
    question_step: StepNumber
    choice: Line | None
    text: OptionalText
    accepted_problems: list[AcceptedProblem]

    @model_validator(mode="after")
    def _says_something(self) -> Answer:
        if self.choice is None and not self.text:
            raise ValueError("choice: an answer needs a choice, a text, or both")
        _refuse_repeated("accepted_problems", [item.id for item in self.accepted_problems])
        return self


class Result(_Message):
    """How a step ended.

    `ok`: done. `failed`: the work needs fixing by an agent. `unavailable`: the
    factory could not do it. `skipped`: there was nothing to do.
    """

    type: Literal["result"]
    from_: Sender = Field(alias="from")
    status: Literal["ok", "failed", "unavailable", "skipped"]
    summary: Text
    problems: list[Problem]
    changes: list[Change]
    commands: list[Command]
    references: list[Reference]

    @model_validator(mode="after")
    def _says_what_failed(self) -> Result:
        _refuse_repeated("problems", [problem.id for problem in self.problems])
        failed = self.problems or any(not command.succeeded for command in self.commands)
        if self.status == "failed" and not failed:
            raise ValueError("problems: a failed result needs a problem or a failed command")
        return self


class Plan(_Message):
    """How the planner splits a goal into tasks."""

    type: Literal["plan"]
    from_: Literal["planner"] = Field(alias="from")
    goal: Line
    outline: Text
    tasks: list[PlannedTask] = Field(min_length=1)

    @model_validator(mode="after")
    def _depends_on_its_own_tasks(self) -> Plan:
        goals = [task.goal for task in self.tasks]
        _refuse_repeated("tasks", goals)
        for index, task in enumerate(self.tasks):
            for goal in task.depends_on:
                if goal not in goals or goal == task.goal:
                    raise ValueError(
                        f"tasks[{index}].depends_on: {goal!r} is not the goal of another task"
                    )
        return self


class Commit(_Message):
    """How the finished work is committed and proposed."""

    type: Literal["commit"]
    from_: Literal["orchestrator"] = Field(alias="from")
    message: Text
    version: Literal["patch", "minor", "major"]
    title: Annotated[Line, Field(max_length=256)]
    description: Text


Message = Annotated[
    Task | Question | Answer | Result | Plan | Commit, Field(discriminator="type")
]
_MESSAGE: TypeAdapter[Message] = TypeAdapter(Message)
# Where the wording of the library would not help an agent.
_REASONS = {"missing": "is missing", "extra_forbidden": "is not a field of this message"}
_KINDS = frozenset({"quality", "conflict", "remark", "violation"})


class InvalidMessage(ValueError):
    """A message that breaks its format; `errors` names every field at fault."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def _refuse_repeated(field: str, values: list[str]) -> None:
    for value in values:
        if values.count(value) > 1:
            raise ValueError(f"{field}: {value!r} appears more than once")


def _place(loc: tuple[int | str, ...]) -> str:
    """Where an error is, as a path into the JSON: `problems[0].file`."""
    path = ""
    # Pydantic names the chosen type and problem kind, which are no fields.
    for before, part in zip(loc, loc[1:], strict=False):
        if isinstance(part, int):
            path += f"[{part}]"
        elif not (isinstance(before, int) and part in _KINDS):
            path += f".{part}" if path else part
    return path


def _described(error: Any) -> str:
    reason = _REASONS.get(error["type"]) or error["msg"].removeprefix("Value error, ")
    place = _place(error["loc"])
    if error["type"].startswith("union_tag_"):
        # The field that chooses the format is missing or wrong itself.
        field = error["ctx"]["discriminator"].strip("'")
        place = f"{place}.{field}" if place else field
        expected = error["ctx"].get("expected_tags")
        reason = f"must be one of {expected}" if expected else "is missing"
    return f"{place}: {reason}" if place else reason


def read_message(text: str) -> Message:
    """The message in one file; `InvalidMessage` when it breaks its format."""
    try:
        return _MESSAGE.validate_json(text)
    except ValidationError as exc:
        raise InvalidMessage([_described(error) for error in exc.errors()]) from exc


def write_message(message: Message) -> str:
    """The content of the message's file."""
    return message.model_dump_json(by_alias=True, indent=2) + "\n"
