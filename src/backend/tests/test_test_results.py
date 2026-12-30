"""Reading what tests found, whatever format their tool writes."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from openfactory.test_results import read_results

_JUNIT = (
    '<testsuites><testsuite name="s"><testcase name="ok"/>'
    '<testcase name="bad"><failure>expected 1</failure></testcase>'
    '<testcase name="broken"><error/></testcase>'
    '<testcase name="later"><skipped/></testcase></testsuite></testsuites>'
)
_TRX = """<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><Results>
<UnitTestResult testName="A.Ok" outcome="Passed"/>
<UnitTestResult testName="A.Later" outcome="NotExecuted"/>
<UnitTestResult testName="A.Bad" outcome="Failed"><Output><ErrorInfo>
<Message>expected 1</Message><StackTrace>at A.Bad()</StackTrace></ErrorInfo></Output>
</UnitTestResult></Results></TestRun>"""
_JEST = {
    "testResults": [
        {
            "name": "a.test.js",
            "status": "failed",
            "assertionResults": [
                {"fullName": "ok", "status": "passed"},
                {"fullName": "bad", "status": "failed", "failureMessages": ["expected 1"]},
                {"fullName": "later", "status": "pending", "failureMessages": []},
            ],
        },
        {"name": "b.test.js", "status": "failed", "message": "no such module", "assertionResults": []},
    ]
}


def _counts(directory: Path, *patterns: str, since: float = 0) -> tuple[int, int, int] | None:
    found = read_results(directory, list(patterns), since)
    return None if found is None else (found[0].total, found[0].failed, found[0].skipped)


def test_junit_files_are_merged_into_one(tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "TEST-x.xml").write_text(_JUNIT, encoding="utf-8")
    found = read_results(tmp_path, ["**/TEST-*.xml", "a/*.xml"], 0)
    assert found is not None
    counts, junit = found
    assert (counts.total, counts.failed, counts.skipped) == (8, 4, 2)
    assert junit.count("expected 1") == 2


def test_other_formats_are_translated(tmp_path: Path) -> None:
    (tmp_path / "x.trx").write_text(_TRX, encoding="utf-8")
    (tmp_path / "jest.json").write_text(json.dumps(_JEST), encoding="utf-8")
    assert _counts(tmp_path, "*.trx") == (3, 1, 1)
    assert _counts(tmp_path, "jest.json") == (4, 2, 1)
    found = read_results(tmp_path, ["*.trx", "jest.json"], 0)
    assert found is not None
    for text in ("at A.Bad()", "no such module", 'name="A.Bad"'):
        assert text in found[1]


def test_what_cannot_be_read_is_no_result(tmp_path: Path) -> None:
    for name, content in {"cut.xml": _JUNIT[:80], "other.xml": "<html/>", "x.json": "[]"}.items():
        (tmp_path / name).write_text(content, encoding="utf-8")
    assert _counts(tmp_path, "*.xml", "*.json", "absent") is None


def test_only_files_that_the_step_wrote_inside_the_project_count(tmp_path: Path) -> None:
    project, outside = tmp_path / "project", tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (outside / "r.xml").write_text(_JUNIT, encoding="utf-8")
    (project / "link.xml").symlink_to(outside / "r.xml")
    (project / "linked").symlink_to(outside)
    old = project / "old.xml"
    old.write_text(_JUNIT, encoding="utf-8")
    os.utime(old, (1, 1))

    patterns = ("*.xml", "linked/*.xml")
    assert _counts(project, *patterns, since=time.time() - 60) is None
