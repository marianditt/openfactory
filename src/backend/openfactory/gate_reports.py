"""What every gate round found, kept whole as files (ADR 0043).

Each round of the checks, quality, and tests gates gets a directory in the
orchestrator's part of the run dossier. It holds the complete output of every
step, one file each, and a record that says how each step ended. State, events,
and inboxes name the round; nobody passes its content on. The orchestrator
reads the files in its view, and the cockpit's reports page serves the same
ones. No other agent's view contains them.
"""

from __future__ import annotations

import re
from pathlib import Path

from .models import GateRound, GateStep, utcnow
from .paths import DOSSIER_DIR

GATES_DIR = f"{DOSSIER_DIR}/orchestrator/gates"
_RECORD = "round.json"
# Colors, cursor movements, and titles: noise in a file, for people and models.
_TERMINAL_CODES = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)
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


def _readable(output: str) -> str:
    """The output without terminal codes, in lines that every agent can read."""
    lines = to_lines(_TERMINAL_CODES.sub("", output))
    return "\n".join(lines) + "\n" if any(lines) else "(no output)\n"


def save_round(
    workspace: Path,
    gate: str,
    steps: list[tuple[GateStep, str]],
    *,
    unavailable: bool = False,
    junit: dict[str, str] | None = None,
) -> GateRound:
    """Keep one gate round: each step's record with its complete output.

    ``junit`` has the results of the steps that ran tests, by step name.
    """
    number = max((_number(entry.name) for entry in _entries(workspace)), default=0) + 1
    directory = workspace / GATES_DIR / f"{number:04d}-{gate}"
    directory.mkdir(parents=True)
    saved = []
    for position, (step, output) in enumerate(steps, start=1):
        # Numbered, so that a check named like another step keeps its own file.
        name = f"{position:02d}-{step.name}.log"
        text = _readable(output)
        (directory / name).write_text(text, encoding="utf-8")
        files = {"output": name, "lines": text.count("\n")}
        if (junit or {}).get(step.name):
            files["results"] = f"{position:02d}-{step.name}.xml"
            (directory / files["results"]).write_text(junit[step.name], encoding="utf-8")
        saved.append(step.model_copy(update=files))
    record = GateRound(
        id=directory.name,
        gate=gate,
        passed=all(step.passed for step in saved),
        unavailable=unavailable,
        finished_at=utcnow(),
        steps=saved,
    )
    # Written last: a round without a record was interrupted and does not count.
    (directory / _RECORD).write_text(record.model_dump_json(indent=2), encoding="utf-8")
    return record


def _entries(workspace: Path) -> list[Path]:
    directory = workspace / GATES_DIR
    return sorted(directory.iterdir()) if directory.is_dir() else []


def _number(name: str) -> int:
    return int(name.split("-", 1)[0])


def list_rounds(workspace: Path) -> list[GateRound]:
    """Every finished gate round of a run, oldest first."""
    return [
        GateRound.model_validate_json((entry / _RECORD).read_text(encoding="utf-8"))
        for entry in _entries(workspace)
        if (entry / _RECORD).is_file()
    ]


def load_round(workspace: Path, round_id: str) -> GateRound:
    record = workspace / GATES_DIR / round_id / _RECORD
    return GateRound.model_validate_json(record.read_text(encoding="utf-8"))


def count_problems(gate_round: GateRound) -> int:
    """How far a failed round is from passing: failed tests, findings, or failed steps."""
    return sum(
        step.findings or (step.tests.failed if step.tests else 0) or 1
        for step in gate_round.steps
        if not step.passed
    )


def read_output(workspace: Path, gate_round: GateRound, step: GateStep) -> str:
    return (workspace / GATES_DIR / gate_round.id / step.output).read_text(encoding="utf-8")


def read_report(workspace: Path, round_id: str, name: str) -> str | None:
    """One file of a round; None unless the round's record names it."""
    known = {
        (gate_round.id, file)
        for gate_round in list_rounds(workspace)
        for step in gate_round.steps
        for file in (step.output, step.results)
        if file
    }
    if (round_id, name) not in known:
        return None
    return (workspace / GATES_DIR / round_id / name).read_text(encoding="utf-8")


def step_result(step: GateStep) -> str:
    """How one step ended, in a few words."""
    if step.passed:
        return f"passed, {step.tests.total} test(s)" if step.tests else "passed"
    if step.findings:
        return f"{step.findings} finding(s)"
    if step.tests and step.tests.failed:
        return f"{step.tests.failed} of {step.tests.total} test(s) failed"
    if step.exit_code is not None:
        return f"failed with exit code {step.exit_code}"
    return "failed" if step.seconds is None else f"stopped after {step.seconds:.0f} s"


def describe_round(gate_round: GateRound) -> str:
    """Where to find what: every step's result, and the file with its output."""
    directory = f"{GATES_DIR}/{gate_round.id}"
    steps = "\n".join(
        f"- {step.name}: {step_result(step)}, `{directory}/{step.output}` ({step.lines} lines)"
        + (f", each test's result as JUnit in `{directory}/{step.results}`" if step.results else "")
        for step in sorted(gate_round.steps, key=lambda step: step.passed)
    )
    return f"Gate: {gate_round.gate}\n\n{steps}"


def failed_steps(gate_round: GateRound) -> str:
    """The failed steps for the human, whose reports page has the rest."""
    return "\n".join(
        f"- {step.name}: {step_result(step)}" for step in gate_round.steps if not step.passed
    )
