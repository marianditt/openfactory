"""What the factory's own steps report: a `result`, and the files it names.

A command's complete output and what its tests found are files, which the step
keeps beside its `result` (`steps`). The `result` says how each command ended
and names them, and never repeats their content.
"""

from __future__ import annotations

import re

from .agents.base import AgentFailure
from .checks import CheckResult, GateOutcome
from .connectors.repos import RebaseResult
from .messages import Change, Command, Reference, Result, to_lines
from .models import utcnow
from .quality import QualityOutcome

# The whole change of the run, beside the result of the step that made or moved it.
DIFF = "changes.diff"
# The phases that judge the change.
GATES = ("checks", "quality", "tests")
# Colors, cursor movements, and titles: noise in a file, for people and models.
_TERMINAL_CODES = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)


def factory_result(step: int, status: str, summary: str, **facts: list) -> Result:
    """A result of the factory; `facts` are its lists that are not empty."""
    return Result.model_validate(
        {
            "type": "result",
            "step": step,
            "from": "factory",
            "time": utcnow(),
            "status": status,
            "summary": summary,
            "problems": [],
            "changes": [],
            "commands": [],
            "references": [],
            **facts,
        }
    )


def reference(
    kind: str, value: object, *, url: str | None = None, state: str | None = None
) -> list[Reference]:
    """A reference as a list, which is empty when there is no value."""
    if not value:
        return []
    given = {"kind": kind, "value": str(value), "url": url or None, "state": state}
    return [Reference.model_validate(given)]


def _readable(output: str) -> str:
    """The output without terminal codes, in lines that every agent can read."""
    lines = to_lines(_TERMINAL_CODES.sub("", output))
    return "\n".join(lines) + "\n" if any(line.strip() for line in lines) else ""


def checks_result(step: int, outcome: GateOutcome) -> tuple[Result, dict[str, str]]:
    """How the checks or the tests ended, with everything they said."""
    ran, status = outcome.results, "ok" if outcome.passed else "failed"
    if outcome.unavailable:
        # The last one holds the reason and is no command of the project.
        ran, status = ran[:-1], "unavailable"
    files: dict[str, str] = {}
    commands = [_command(position, check, files) for position, check in enumerate(ran, start=1)]
    if outcome.unavailable:
        summary = outcome.results[-1].output
    elif outcome.passed:
        summary = f"All {len(commands)} command(s) succeeded"
    else:
        failed = [command for command in commands if not command.succeeded]
        summary = "\n".join(f"{command.name}: {_ending(command)}" for command in failed)
    summary, problems = summary or "No reason was given", _code_problems(step, ran)
    return factory_result(step, status, summary, commands=commands, problems=problems), files


def _code_problems(step: int, ran: list[CheckResult]) -> list[dict]:
    """What the failed checks found, numbered across all of them."""
    return [
        {
            "kind": "code",
            "id": f"{step}.{number}",
            "check": check,
            "rule": found.rule,
            "file": found.file,
            "line": found.line,
            "message": found.message,
        }
        for number, (check, found) in enumerate(
            ((check.name, found) for check in ran for found in check.findings), start=1
        )
    ]


def _command(position: int, check: CheckResult, files: dict[str, str]) -> Command:
    """The command as its message names it; what it left is added to `files`."""
    # Numbered, so that a check named like another one keeps its own files.
    name = f"{position:02d}-{check.name}"
    left = {f"{name}.log": _readable(check.output), f"{name}.xml": check.junit}
    files |= {file: content for file, content in left.items() if content}
    return Command(
        name=check.name,
        command=check.command,
        exit_code=check.exit_code,
        seconds=check.seconds,
        output_file=f"{name}.log" if f"{name}.log" in files else None,
        results_file=f"{name}.xml" if check.junit else None,
        tests=check.tests,
    )


def _ending(command: Command) -> str:
    """How a failed command ended, in a few words."""
    if command.tests and command.tests.failed:
        return f"{command.tests.failed} of {command.tests.total} test(s) failed"
    if command.exit_code is not None:
        return f"failed with exit code {command.exit_code}"
    return "failed" if command.seconds is None else f"stopped after {command.seconds:.0f} s"


def quality_result(step: int, outcome: QualityOutcome) -> Result:
    if outcome.unavailable:
        return factory_result(step, "unavailable", outcome.error or "The analyzers said nothing")
    findings = sorted(outcome.findings, key=lambda item: (item.file, item.line, item.rule))
    unruled = ", ".join(outcome.unruled_languages)
    note = f". No source rules for: {unruled}" if unruled else ""
    if not findings:
        return factory_result(step, "ok", f"No quality findings{note}")
    problems = [
        {
            "kind": "quality",
            "id": f"{step}.{number}",
            "rule": item.rule,
            "message": item.message,
            "file": item.file,
            "line": item.line,
            "source": item.code,
            "fix": item.fix,
            "fingerprint": item.fingerprint,
        }
        for number, item in enumerate(findings, start=1)
    ]
    files = len({item.file for item in findings})
    summary = f"{len(findings)} finding(s) in {files} file(s){note}"
    return factory_result(step, "failed", summary, problems=problems)


def conflict_result(step: int, report: RebaseResult) -> Result:
    """A rebase that stopped: Git's own words, and every file it could not merge."""
    base = report.base_branch or "the base branch"
    stopped = Command(
        name="rebase",
        command=f"git rebase {base}",
        exit_code=1,
        seconds=None,
        output_file=None,
        results_file=None,
        tests=None,
    )
    return factory_result(
        step,
        "failed",
        report.output.strip() or f"The rebase onto {base} stopped",
        problems=[
            {
                "kind": "conflict",
                "id": f"{step}.{number}",
                "file": path,
                "message": "Changed on both sides",
            }
            for number, path in enumerate(report.conflicts, start=1)
        ],
        commands=[stopped],
        references=reference("base", report.base_sha) + reference("commit", report.head_sha),
    )


def violation_result(step: int, failure: AgentFailure, changes: list[Change]) -> Result:
    """An agent broke a rule twice; `changes` are those of its allowed files."""
    return factory_result(
        step,
        "failed",
        f"The {failure.agent.label} broke a rule, also in its second attempt",
        problems=[
            {
                "kind": "violation",
                "id": f"{step}.{number}",
                "rule": violation.rule,
                "file": violation.file,
                "message": violation.message,
            }
            for number, violation in enumerate(failure.violations, start=1)
        ],
        changes=changes,
    )


def count_problems(result: Result) -> int:
    """How far a failed gate is from passing: its findings, failed tests, and failed commands."""
    failed = [command for command in result.commands if not command.succeeded]
    tests = [(command.tests.failed if command.tests else 0) or 1 for command in failed]
    return len(result.problems) + sum(tests)
