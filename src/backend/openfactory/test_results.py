"""What the tests of one step found, as one JUnit file whatever ran them.

Most tools write JUnit themselves, often one file per class or package. .NET
and Jest have formats of their own, which are translated. Everything is read
from the gate's copy of the workspace, where a project's commands can leave
anything: links are not followed, and what cannot be read counts as no result.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path

from .models import TestCounts

# Far beyond any real report; reading must not fill the memory.
_SIZE_LIMIT = 50_000_000
_TRX = "{http://microsoft.com/schemas/VisualStudio/TeamTest/2010}"


def _result_files(directory: Path, patterns: list[str], since: float) -> list[Path]:
    """The regular files that this step wrote, none of them outside the directory."""
    root = directory.resolve()
    return sorted(
        path
        for path in {path for pattern in patterns for path in directory.glob(pattern)}
        if path.is_file()
        and path.resolve() == root / path.relative_to(directory)
        and path.stat().st_mtime >= since
        and path.stat().st_size <= _SIZE_LIMIT
    )


def _case(suite: ET.Element, name: str, outcome: str, details: str) -> None:
    """Add one translated test; the outcome is JUnit's word for it, '' when it passed."""
    case = ET.SubElement(suite, "testcase", name=name, classname=suite.get("name", ""))
    if outcome:
        ET.SubElement(case, outcome).text = details


def _from_trx(root: ET.Element, name: str) -> ET.Element:
    suite = ET.Element("testsuite", name=name)
    outcomes = {"Passed": "", "NotExecuted": "skipped"}
    for result in root.iter(f"{_TRX}UnitTestResult"):
        details = "\n".join(
            text.strip()
            for error in result.iter(f"{_TRX}ErrorInfo")
            for text in error.itertext()
            if text.strip()
        )
        outcome = outcomes.get(result.get("outcome", ""), "failure")
        _case(suite, result.get("testName", ""), outcome, details)
    return suite


def _from_jest(report: dict) -> ET.Element:
    suites = ET.Element("testsuites")
    outcomes = {"passed": "", "failed": "failure"}
    for file in report["testResults"]:
        suite = ET.SubElement(suites, "testsuite", name=file["name"])
        for test in file["assertionResults"]:
            details = "\n".join(test.get("failureMessages") or [])
            _case(suite, test["fullName"], outcomes.get(test["status"], "skipped"), details)
        if file["status"] == "failed" and not file["assertionResults"]:
            # The file itself could not run.
            _case(suite, file["name"], "error", file.get("message") or "")
    return suites


def _suites(path: Path) -> list[ET.Element]:
    """The test suites in one file, as JUnit."""
    if path.suffix == ".json":
        root = _from_jest(json.loads(path.read_bytes()))
    else:
        # The parser limits how far entities may expand.
        root = ET.parse(path).getroot()  # noqa: S314
        if root.tag == f"{_TRX}TestRun":
            root = _from_trx(root, path.stem)
    if root.tag == "testsuites":
        return list(root)
    return [root] if root.tag == "testsuite" else []


def read_results(
    directory: Path, patterns: list[str], since: float
) -> tuple[TestCounts, str] | None:
    """The counts and the JUnit text of what a step's tests wrote; None without any."""
    merged = ET.Element("testsuites")
    for path in _result_files(directory, patterns, since):
        try:
            merged.extend(_suites(path))
        except (ET.ParseError, ValueError, KeyError, TypeError, AttributeError):
            # Cut off or not what its name promises; the step's output tells why.
            continue
    if not len(merged):
        return None
    cases = list(merged.iter("testcase"))
    counts = TestCounts(
        total=len(cases),
        failed=sum(1 for case in cases if {"failure", "error"} & {part.tag for part in case}),
        skipped=sum(1 for case in cases if case.find("skipped") is not None),
    )
    ET.indent(merged)
    return counts, ET.tostring(merged, encoding="unicode")
