"""What the factory's own steps report, and the complete files beside it."""

from __future__ import annotations

from openfactory.checks import CheckResult, GateOutcome
from openfactory.connectors.repos import RebaseResult
from openfactory.factory_results import (
    checks_result,
    conflict_result,
    count_problems,
    quality_result,
)
from openfactory.models import TestCounts as Counts
from openfactory.quality import Finding, QualityOutcome


def _failed(name: str = "tests", output: str = "x", **values) -> CheckResult:
    return CheckResult(name, f"make {name}", output, exit_code=1, seconds=2.0, **values)


def test_the_whole_output_of_every_command_is_a_file() -> None:
    long = "".join(f"line {number}\n" for number in range(50_000))
    passed = CheckResult("lint", "make lint", "fine", exit_code=0)

    result, files = checks_result(4, GateOutcome([_failed(output=long), passed]))

    assert (result.status, result.step, result.from_) == ("failed", 4, "factory")
    assert [command.output_file for command in result.commands] == ["01-tests.log", "02-lint.log"]
    assert files == {"01-tests.log": long, "02-lint.log": "fine\n"}


def test_output_is_readable_and_long_lines_lose_nothing() -> None:
    line = "".join(chr(ord("a") + number % 26) for number in range(5000))
    outcome = GateOutcome([_failed(output=f"\x1b[31mred\x1b[0m\r\n10%\r20%\n\n{line}\n")])

    text = checks_result(1, outcome)[1]["01-tests.log"]

    assert text.startswith("red\n10%\n20%\n\n")
    folded = text.removeprefix("red\n10%\n20%\n\n").splitlines()
    assert max(map(len, folded)) < 2000
    assert "".join(folded) == line


def test_a_command_names_only_what_it_left() -> None:
    counts = Counts(total=3, failed=1, skipped=0)
    silent, tested = _failed("setup", " \n"), _failed("setup", "1 failed", junit="<x/>", tests=counts)

    result, files = checks_result(1, GateOutcome([silent, tested]))

    first, second = result.commands
    assert (first.output_file, first.results_file) == (None, None)
    # Commands of one name keep their own files.
    assert (second.output_file, second.results_file) == ("02-setup.log", "02-setup.xml")
    assert files == {"02-setup.log": "1 failed\n", "02-setup.xml": "<x/>"}


def test_the_summary_says_how_each_command_failed() -> None:
    counts = Counts(total=3, failed=2, skipped=0)
    outcome = GateOutcome(
        [
            CheckResult("lint", "make lint", "", exit_code=0),
            _failed("unit", tests=counts),
            _failed("types"),
            CheckResult("e2e", "make e2e", "", seconds=60.0),
            CheckResult("tools", "install-tools", "no such tool"),
        ]
    )
    result, _ = checks_result(1, outcome)
    assert result.summary == [
        "unit: 2 of 3 test(s) failed",
        "types: failed with exit code 1",
        "e2e: stopped after 60 s",
        "tools: failed",
    ]
    assert count_problems(result) == 5


def test_checks_that_could_not_run_say_why_and_blame_no_command() -> None:
    ran = CheckResult("setup", "make setup", "", exit_code=0)
    down = CheckResult("docker", "docker", "no daemon")
    result, _ = checks_result(1, GateOutcome([ran, down], unavailable=True))
    assert (result.status, result.summary) == ("unavailable", ["no daemon"])
    assert [command.name for command in result.commands] == ["setup"]


def test_quality_problems_are_complete_and_ordered_by_file() -> None:
    findings = [
        Finding(
            analyzer="lizard",
            rule="complexity",
            file=file,
            line=line,
            code="def a():\n  pass",
            message="Complexity is 11, the limit is 10.",
            fix="Split it.",
            fingerprint="f1",
        )
        for file, line in (("b.py", 1), ("a.py", 7), ("a.py", 2))
    ]
    result = quality_result(9, QualityOutcome(findings))

    assert (result.status, result.summary) == ("failed", ["3 finding(s) in 2 file(s)"])
    places = [(item.id, item.file, item.line) for item in result.problems]
    assert places == [("9.1", "a.py", 2), ("9.2", "a.py", 7), ("9.3", "b.py", 1)]
    first = result.problems[0]
    assert (first.rule, first.message) == ("complexity", "Complexity is 11, the limit is 10.")
    assert (first.source, first.fix, first.fingerprint) == (["def a():", "  pass"], ["Split it."], "f1")
    assert count_problems(result) == 3


def test_quality_without_findings_or_without_an_answer() -> None:
    assert quality_result(1, QualityOutcome([])).status == "ok"
    broken = quality_result(1, QualityOutcome([], unavailable=True, error="crashed"))
    assert (broken.status, broken.summary) == ("unavailable", ["crashed"])


def test_a_stopped_rebase_names_every_file_and_gits_own_words() -> None:
    report = RebaseResult(
        status="conflict",
        base_branch="main",
        base_sha="abc",
        head_sha="def",
        conflicts=["app.py", "b.py"],
        output="CONFLICT (content)",
    )
    result = conflict_result(7, report)
    assert (result.status, result.summary) == ("failed", ["CONFLICT (content)"])
    assert [(item.id, item.file) for item in result.problems] == [("7.1", "app.py"), ("7.2", "b.py")]
    assert [(item.kind, item.value) for item in result.references] == [
        ("base", "abc"),
        ("commit", "def"),
    ]


def test_a_rebase_can_stop_without_naming_a_file() -> None:
    result = conflict_result(7, RebaseResult(status="conflict"))
    assert (result.status, result.problems) == ("failed", [])
    assert result.summary == ["The rebase onto the base branch stopped"]
