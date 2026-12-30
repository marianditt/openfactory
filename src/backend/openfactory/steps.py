"""What happened in each step of a run, in one numbered folder per step (ADR 0048).

A step is one visit to a state of the workflow, such as `0007-tester`. The
folders are beside the database and never in the project's copy, so nothing in
them can be committed. A run does one thing at a time: the step that is going on
is always its last one.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .models import ModelChoice, utcnow

_RECORD = "step.json"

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
    # Only agents have attempts.
    attempts: list[Attempt] = []

    @property
    def open(self) -> bool:
        return self.status in ("running", "waiting")


class StepFolders:
    """The step folders of every run."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def begin(self, run_id: str, phase: str) -> None:
        """Start the next step, or go on with the one that waited for the human."""
        folder = self._last(run_id)
        if folder is not None:
            step = _read(folder)
            if step.status == "waiting":
                _write(folder, step.model_copy(update={"status": "running"}))
                return
        number = _number(folder) + 1 if folder else 1
        folder = self.root / run_id / f"{number:04d}-{phase}"
        folder.mkdir(parents=True, exist_ok=True)
        _write(folder, Step(phase=phase, status="running", started_at=utcnow()))

    def wait(self, run_id: str) -> None:
        """The step asked the human and goes on with the answer."""
        folder = self._current(run_id)
        _write(folder, _read(folder).model_copy(update={"status": "waiting"}))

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
        _write(
            folder,
            step.model_copy(update={"status": status, "ended_at": now, "attempts": attempts}),
        )

    def begin_attempt(self, run_id: str, choice: ModelChoice) -> None:
        folder = self._current(run_id)
        step = _read(folder)
        attempt = Attempt(account=choice.account, model=choice.model, started_at=utcnow())
        _write(folder, step.model_copy(update={"attempts": [*step.attempts, attempt]}))

    def end_attempt(self, run_id: str, outcome: AttemptOutcome) -> None:
        """How the last attempt ended; its result can still prove invalid later."""
        folder = self._current(run_id)
        step = _read(folder)
        for attempt in step.attempts[-1:]:
            attempt.ended_at = attempt.ended_at or utcnow()
            attempt.outcome = outcome
        _write(folder, step)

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


def _read(folder: Path) -> Step:
    return Step.model_validate_json((folder / _RECORD).read_text(encoding="utf-8"))


def _write(folder: Path, step: Step) -> None:
    """Replace the record at once, so that nobody ever reads half of it."""
    draft = folder / f".{_RECORD}"
    draft.write_text(step.model_dump_json(indent=2) + "\n", encoding="utf-8")
    draft.replace(folder / _RECORD)
