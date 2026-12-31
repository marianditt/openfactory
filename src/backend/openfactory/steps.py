"""What happened in each step of a run, in one numbered folder per step (ADR 0048).

A step is one visit to a state of the workflow, such as `0007-tester`. The
folders are beside the database and never in the project's copy, so nothing in
them can be committed. A run does one thing at a time: the step that is going on
is always its last one. What came out of a step is in its `out` folder: one or
more messages, and the files they name. The human's order, which starts the run,
is step 0.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .activity import Activity, read_activity
from .messages import Answer, Message, Question, Result, Task, read_message, write_message
from .models import ModelChoice, utcnow

_RECORD = "step.json"
_MEMORY = "memory.md"
_ACTIVITY = "activity.jsonl"
_ORDER = "0000-human"
# What the human wants from the run, which every agent reads.
ORDER = f"{_ORDER}/out/task.json"

AttemptOutcome = Literal[
    "ok", "invalid_result", "limit", "signed_out", "crashed", "interrupted"
]


class Attempt(BaseModel):
    """One try of an agent at its step, on one model."""

    account: str
    model: str
    started_at: datetime
    ended_at: datetime | None = None
    outcome: AttemptOutcome | None = None


class Step(BaseModel):
    """Whether a step ran through; what came out of it is not said here."""

    phase: str
    status: Literal["running", "waiting", "done", "failed", "cancelled"]
    started_at: datetime
    ended_at: datetime | None = None
    # The files of earlier steps it was given, such as `0003-orchestrator/out/task.json`.
    received: list[str] = []
    # Only agents have attempts.
    attempts: list[Attempt] = []

    @property
    def open(self) -> bool:
        return self.status in ("running", "waiting")


class RecordedStep(Step):
    """A step with what it left, as the cockpit shows it."""

    number: int
    # How its work ended, when it says so: a step of a gate runs through (`done`)
    # also when it finds problems (`failed`).
    outcome: Literal["ok", "failed", "unavailable", "skipped"] | None = None
    # What a waiting step asks about, a `Question.topic`.
    asks: str | None = None
    # What it wrote, by place, such as `0003-orchestrator/out/task.json`.
    files: list[str] = []


def beside(file: str, name: str) -> str:
    """The place of a file that the message in `file` names."""
    return str(Path(file).with_name(name))


def with_named_files(messages: Mapping[str, Message]) -> list[str]:
    """The files of these messages, each with the files its commands name."""
    files: list[str] = []
    for file, message in messages.items():
        files.append(file)
        for command in message.commands if isinstance(message, Result) else ():
            named = (command.output_file, command.results_file)
            files += [beside(file, name) for name in named if name]
    return files


class StepFolders:
    """The step folders of every run."""

    def __init__(self, root: Path) -> None:
        self.root = root
        # Told the run, the step, and whether only the step's activity grew.
        self.on_change: Callable[[str, int, bool], None] = lambda *_: None

    def order(self, run_id: str, task: Task) -> None:
        """Keep what the human wants from the run, as the step before the first."""
        folder = self.root / run_id / _ORDER
        folder.mkdir(parents=True, exist_ok=True)
        _put(folder, task, {})
        self._write(
            folder, Step(phase="human", status="done", started_at=task.time, ended_at=task.time)
        )

    def begin(self, run_id: str, phase: str) -> None:
        """Start the next step, or go on with the one that waited for the human."""
        folder = self._last(run_id)
        if folder is not None:
            step = _read(folder)
            if step.status == "waiting":
                self._write(folder, step.model_copy(update={"status": "running"}))
                self.note(run_id, Activity(kind="answered"))
                return
        number = _number(folder) + 1 if folder else 1
        folder = self.root / run_id / f"{number:04d}-{phase}"
        folder.mkdir(parents=True, exist_ok=True)
        self._write(folder, Step(phase=phase, status="running", started_at=utcnow()))

    def wait(self, run_id: str) -> None:
        """The step asked the human and goes on with the answer."""
        folder = self._current(run_id)
        self._write(folder, _read(folder).model_copy(update={"status": "waiting"}))
        self.note(run_id, Activity(kind="asked"))

    def end(self, run_id: str, status: Literal["done", "failed", "cancelled"]) -> None:
        """Close the step that is going on, if there is one."""
        folder = self._last(run_id)
        if folder is None:
            return
        step = _read(folder)
        if not step.open:
            return
        now = utcnow()
        attempts = [
            attempt
            if attempt.outcome
            else attempt.model_copy(update={"ended_at": now, "outcome": "interrupted"})
            for attempt in step.attempts
        ]
        self._write(
            folder,
            step.model_copy(update={"status": status, "ended_at": now, "attempts": attempts}),
        )

    def begin_attempt(self, run_id: str, choice: ModelChoice) -> None:
        folder = self._current(run_id)
        step = _read(folder)
        attempt = Attempt(account=choice.account, model=choice.model, started_at=utcnow())
        self._write(folder, step.model_copy(update={"attempts": [*step.attempts, attempt]}))

    def end_attempt(self, run_id: str, outcome: AttemptOutcome) -> None:
        """How the last attempt ended; its result can still prove invalid later."""
        folder = self._current(run_id)
        step = _read(folder)
        for attempt in step.attempts[-1:]:
            attempt.ended_at = attempt.ended_at or utcnow()
            attempt.outcome = outcome
        self._write(folder, step)

    def note(self, run_id: str, activity: Activity) -> None:
        """Add what just happened to the step that is going on."""
        folder = self._current(run_id)
        attempt = len(_read(folder).attempts) or None
        with (folder / _ACTIVITY).open("a", encoding="utf-8") as file:
            file.write(activity.model_copy(update={"attempt": attempt}).line())
        self.on_change(run_id, _number(folder), True)

    def activity(self, run_id: str, step: int, after: int = 0) -> list[Activity]:
        """What happened in this step so far, without its first `after` entries."""
        files = (self.root / run_id).glob(f"{step:04d}-*/{_ACTIVITY}")
        entries = [entry for file in files for entry in read_activity(file.read_text("utf-8"))]
        return entries[after:]

    def every(self, run_id: str) -> list[RecordedStep]:
        """All steps of the run in order; none for a run from before there were steps."""
        directory = self.root / run_id
        folders = directory.glob(f"*/{_RECORD}")
        return [self._recorded(record.parent) for record in sorted(folders)]

    def _recorded(self, folder: Path) -> RecordedStep:
        step = _read(folder)
        result, question = _message_in(folder, "result.json"), None
        if step.status == "waiting":
            question = _message_in(folder, "question.json")
        own = [folder / _MEMORY, *sorted(folder.glob("out/[!.]*"))]
        return RecordedStep(
            **step.model_dump(),
            number=_number(folder),
            outcome=result.status if isinstance(result, Result) else None,
            asks=question.topic if isinstance(question, Question) else None,
            files=[str(file.relative_to(folder.parent)) for file in own if file.is_file()],
        )

    def number(self, run_id: str) -> int:
        """The number of the step that is going on."""
        return _number(self._current(run_id))

    def put(self, run_id: str, message: Message, files: dict[str, str] | None = None) -> str:
        """Store what came out of the step; the message's place among the run's steps.

        `files` are the ones the message names, by name.
        """
        folder = self._current(run_id)
        file = _put(folder, message, files or {})
        self.on_change(run_id, _number(folder), False)
        return file

    def ask(self, run_id: str, question: Question) -> str:
        """Store the step's question once: the step asks it again when it goes on."""
        folder = self._current(run_id)
        asked = folder / "out" / "question.json"
        if asked.is_file():
            return str(asked.relative_to(folder.parent))
        return _put(folder, question, {})

    def text(self, run_id: str, file: str) -> str:
        return (self.root / run_id / file).read_text(encoding="utf-8")

    def message(self, run_id: str, file: str) -> Message:
        return read_message(self.text(run_id, file))

    def results(self, run_id: str, *phases: str) -> dict[str, Result]:
        """The results of these phases by their files, oldest first."""
        found = {file: self.message(run_id, file) for file in self._out(run_id, "result.json")}
        return {
            file: message
            for file, message in found.items()
            if isinstance(message, Result) and Path(file).parts[0].split("-", 1)[1] in phases
        }

    def answers(self, run_id: str) -> list[str]:
        """The files of everything the human said in this run, oldest first."""
        found = {file: self.message(run_id, file) for file in self._out(run_id, "answer.json")}
        return [
            file for file, message in found.items() if isinstance(message, Answer) and message.text
        ]

    def finished_with(self, run_id: str, phase: str, file: str) -> list[Message]:
        """What the finished steps of a phase handed in that had been given this file."""
        found: list[Message] = []
        for folder in sorted((self.root / run_id).glob(f"*-{phase}")):
            step = _read(folder)
            if step.status == "done" and file in step.received:
                found += [
                    read_message(path.read_text(encoding="utf-8"))
                    for path in sorted(folder.glob("out/*.json"))
                ]
        return found

    def with_questions(self, run_id: str, answers: list[str]) -> list[str]:
        """The files of these answers, each one after the question it answers."""
        files: list[str] = []
        for file in answers:
            answer = self.message(run_id, file)
            assert isinstance(answer, Answer)
            files += self._out(run_id, "question.json", f"{answer.question_step:04d}-*")
            files.append(file)
        return files

    def _out(self, run_id: str, name: str, step: str = "*") -> list[str]:
        directory = self.root / run_id
        found = directory.glob(f"{step}/out/{name}")
        return sorted(str(file.relative_to(directory)) for file in found)

    def receive(self, run_id: str, files: list[str]) -> None:
        """Note what the step was given; a repeated attempt is given the same."""
        folder = self._current(run_id)
        self._write(folder, _read(folder).model_copy(update={"received": files}))

    def remember(self, run_id: str, memory: str) -> None:
        """Keep the agent's memory as this step left it."""
        _replace(self._current(run_id) / _MEMORY, memory)

    def seen_by(self, run_id: str, phase: str) -> dict[str, Path]:
        """Every file an agent wrote or was given in its steps, by its place."""
        directory = self.root / run_id
        found: set[str] = set()
        for folder in directory.glob(f"*-{phase}"):
            if not (folder / _RECORD).is_file():
                continue
            found.update(_read(folder).received)
            own = [folder / _MEMORY, *folder.glob("out/*.json")]
            found.update(str(file.relative_to(directory)) for file in own if file.is_file())
        return {name: directory / name for name in sorted(found)}

    def _write(self, folder: Path, step: Step) -> None:
        _replace(folder / _RECORD, step.model_dump_json(indent=2) + "\n")
        self.on_change(folder.parent.name, _number(folder), False)

    def _last(self, run_id: str) -> Path | None:
        directory = self.root / run_id
        folders = directory.iterdir() if directory.is_dir() else ()
        # A folder without its record was cut off before the step began.
        begun = (folder for folder in folders if (folder / _RECORD).is_file())
        return max(begun, key=_number, default=None)

    def _current(self, run_id: str) -> Path:
        folder = self._last(run_id)
        if folder is None:
            raise RuntimeError(f"run {run_id} has not begun a step")
        return folder


def _number(folder: Path) -> int:
    return int(folder.name.split("-", 1)[0])


def _message_in(folder: Path, name: str) -> Message | None:
    file = folder / "out" / name
    return read_message(file.read_text("utf-8")) if file.is_file() else None


def _read(folder: Path) -> Step:
    return Step.model_validate_json((folder / _RECORD).read_text(encoding="utf-8"))


def _put(folder: Path, message: Message, files: dict[str, str]) -> str:
    out = folder / "out"
    out.mkdir(exist_ok=True)
    for name, content in files.items():
        _replace(out / name, content)
    # Written last: whoever finds the message finds what it names.
    target = out / f"{message.type}.json"
    _replace(target, write_message(message))
    return str(target.relative_to(folder.parent))


def _replace(target: Path, content: str) -> None:
    """Write a file at once, so that nobody ever reads half of it."""
    draft = target.with_name(f".{target.name}")
    draft.write_text(content, encoding="utf-8")
    draft.replace(target)
