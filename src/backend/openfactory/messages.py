"""The messages that agents, the factory, and the human pass to each other.

There are six types (ADR 0047), each with one fixed set of fields. A message is
one JSON object in one file. Nothing is optional: a field without a value is
`null` or an empty list, an unknown field is refused, and an error names the
field. `docs/messages.md` describes every field with an example.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Any, Literal, get_args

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

from .models import AgentRole, TestCounts, utcnow
from .quality_scan import limit_message

# Agents read files by lines and cannot page through a single endless one.
LINE_LENGTH = 1500


def to_lines(text: str) -> list[str]:
    """The text as lines of a length that every agent can read."""
    plain = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    return [
        line[start : start + LINE_LENGTH]
        for line in plain.split("\n")
        for start in range(0, len(line) or 1, LINE_LENGTH)
    ]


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


# The JSON schemas say the same as the validators, for the agents' tools.
# One short line, such as a name, a path, or a title.
Line = Annotated[
    str,
    Field(json_schema_extra={"pattern": r"^[^\r\n]*\S[^\r\n]*$", "maxLength": LINE_LENGTH}),
    AfterValidator(_one_line),
]
# Trackers and pull requests take no longer title.
Title = Annotated[Line, Field(max_length=256, json_schema_extra={"maxLength": 256})]
# Text of any length, stored as a list of lines; `[]` when there is none. A
# writer gives one string.
OptionalText = Annotated[list[str], BeforeValidator(_as_lines, json_schema_input_type=str)]
_NOT_BLANK = Annotated[str, Field(json_schema_extra={"pattern": r"\S"})]
Text = Annotated[
    list[str],
    BeforeValidator(_as_lines, json_schema_input_type=_NOT_BLANK),
    AfterValidator(_not_blank),
]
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
    """What the quality gate found in one place."""

    kind: Literal["quality"]
    id: ProblemId
    rule: Line
    message: Line
    file: Line
    line: LineNumber
    source: Text
    fix: Text
    # Recognizes the same code in a later run, wherever its lines stand.
    fingerprint: Line

    @model_validator(mode="before")
    @classmethod
    def _reads_the_earlier_format(cls, data: object) -> object:
        """Finished runs keep `metric`, `measured` and `limit` in their files."""
        if not isinstance(data, dict) or data.keys() & {"rule", "message"}:
            return data
        metric, measured, limit = (data.get(name) for name in ("metric", "measured", "limit"))
        if not (isinstance(metric, str) and type(measured) is int and type(limit) is int):
            return data
        rest = {k: v for k, v in data.items() if k not in ("metric", "measured", "limit")}
        return {**rest, "rule": metric, "message": limit_message(metric, measured, limit)}


class CodeProblem(_Strict):
    """What a check found in one place, such as a linter or a compiler."""

    kind: Literal["code"]
    id: ProblemId
    # The name of the command that found it.
    check: Line
    rule: Line | None
    file: Line
    line: LineNumber
    message: Text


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
    for_: Literal["orchestrator", "tester", "implementer", "planner"] = Field(
        alias="for", description="Who has to act on it."
    )
    file: Line | None = Field(description="Its path from the workspace root, or null.")
    line: LineNumber | None
    problem: Text = Field(description="What is wrong.")
    expected: Text = Field(description="What has to be true instead.")


class ViolationProblem(_Strict):
    """A rule that an agent broke, as the factory found it."""

    kind: Literal["violation"]
    id: ProblemId
    rule: Literal["outside_view", "invalid_result", "commit_during_conflict"]
    file: Line | None
    message: Text


Problem = Annotated[
    QualityProblem | CodeProblem | ConflictProblem | RemarkProblem | ViolationProblem,
    Field(discriminator="kind"),
]

# What the factory itself found: the only problems that are passed on as they are.
Finding = Annotated[QualityProblem | CodeProblem | ConflictProblem, Field(discriminator="kind")]


# ── parts of messages ───────────────────────────────────────────────────────


class Interface(_Strict):
    """Something the tests use and the source provides."""

    name: Line
    location: Line = Field(description="The exact import, or where to find it.")
    signature: Text = Field(
        description="Every parameter, the types with all their fields, the result, and the errors."
    )
    needs: OptionalText = Field(
        description="What it needs around it, such as a provider or a request it sends; may be empty."
    )


class PlannedTask(_Strict):
    """One step of a plan, which becomes one issue."""

    goal: Title = Field(description="The issue's title: short and imperative.")
    context: OptionalText = Field(description="What this step delivers and how, in Markdown.")
    requirements: list[Text] = Field(
        min_length=1, description="Its acceptance criteria, each one testable."
    )
    depends_on: list[Line] = Field(
        description="The goals of the tasks that have to be done before, word for word."
    )


class Option(_Strict):
    choice: Line
    effect: Line = Field(description="What happens when it is chosen.")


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
    goal: Line = Field(description="What to reach, in one line.")
    context: OptionalText = Field(
        description="What helps to understand it, such as the failure to fix; may be empty."
    )
    requirements: list[Text] = Field(description="What has to be true in the end, one by one.")
    interfaces: list[Interface] = Field(
        description="What the tests use and the source provides; the same words for both."
    )
    # What the factory found and the receiver has to fix, as it found it.
    problems: list[Finding]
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
    text: Text = Field(description="The question itself.")
    reason: Text = Field(description="Why you need to know it, and what depends on it.")
    options: list[Option] = Field(
        description="The answers to choose from, or an empty list for an open question."
    )
    recommendation: Line | None = Field(
        description="The choice you would make, word for word, or null."
    )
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
    summary: Text = Field(description="What you did or found, for whoever continues.")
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
    goal: Title = Field(description="A short, imperative title for what the plan reaches.")
    outline: Text = Field(
        description="The numbered steps that reach it and the problem they solve, in Markdown."
    )
    tasks: list[PlannedTask] = Field(
        min_length=1, description="One for each step of the outline, in its order."
    )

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
    message: Text = Field(description="The commit message.")
    version: Literal["patch", "minor", "major"] = Field(description="What the change means for users.")
    title: Title = Field(description="The pull request's title.")
    description: Text = Field(description="The pull request's description, in Markdown.")


Message = Annotated[
    Task | Question | Answer | Result | Plan | Commit, Field(discriminator="type")
]
_MESSAGE: TypeAdapter[Message] = TypeAdapter(Message)
# Where the wording of the library would not help an agent.
_REASONS = {"missing": "is missing", "extra_forbidden": "is not a field of this message"}
_KINDS = frozenset(
    get_args(problem.model_fields["kind"].annotation)[0] for problem in get_args(get_args(Problem)[0])
)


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


def human_task(text: str) -> Task:
    """What the human wants, in their words: the first line is the goal."""
    goal, *context = to_lines(text.strip())
    return Task.model_validate(
        {
            "type": "task",
            "step": 0,
            "from": "human",
            "time": utcnow(),
            "to": None,
            "goal": goal,
            "context": "\n".join(context),
            "requirements": [],
            "interfaces": [],
            "problems": [],
            "answers": None,
        }
    )


# ── messages as people read them ────────────────────────────────────────────


def as_text(message: Task | Question | Result) -> str:
    """What a message says, for the run log and the questions to the human."""
    if isinstance(message, Task):
        parts = _task_parts(message)
    elif isinstance(message, Question):
        parts = _question_parts(message)
    else:
        parts = [_joined(message.summary), *(remark_text(item) for item in _remarks(message))]
    return "\n\n".join(part for part in parts if part)


def asked_text(question: Question) -> str:
    """A question whose options the human sees as buttons."""
    return f"{_joined(question.text)}\n\n{_joined(question.reason)}"


def remark_text(remark: RemarkProblem) -> str:
    place = remark.file or ""
    if remark.file and remark.line:
        place += f":{remark.line}"
    problem = _joined(remark.problem)
    return f"{place}: {problem}\nExpected: {_joined(remark.expected)}".removeprefix(": ")


def _remarks(result: Result) -> list[RemarkProblem]:
    return [item for item in result.problems if isinstance(item, RemarkProblem)]


def _joined(lines: list[str]) -> str:
    return "\n".join(lines).strip()


def _bullets(items: list[str]) -> str:
    return "\n".join("- " + item.replace("\n", "\n  ") for item in items)


def _task_parts(task: Task) -> list[str]:
    interfaces = [
        "\n".join(
            [f"{item.name} ({item.location})", *item.signature, *(f"Needs: {n}" for n in item.needs)]
        )
        for item in task.interfaces
    ]
    return [
        task.goal,
        _joined(task.context),
        _bullets([_joined(item) for item in task.requirements]),
        _bullets(interfaces),
        _bullets([_found(problem) for problem in task.problems]),
    ]


def _found(problem: Finding) -> str:
    """A problem that the factory found, in short."""
    line = "" if isinstance(problem, ConflictProblem) else f":{problem.line}"
    # A quality finding's message is one sentence, every other one lines of text.
    said = problem.message if isinstance(problem, QualityProblem) else _joined(problem.message)
    return f"{problem.file}{line}: {said}"


def _question_parts(question: Question) -> list[str]:
    advice = f"Recommended: {question.recommendation}" if question.recommendation else ""
    return [
        _joined(question.text),
        _joined(question.reason),
        _bullets([f"{option.choice}: {option.effect}" for option in question.options]),
        advice,
    ]
