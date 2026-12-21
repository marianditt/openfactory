"""Gate reports reduced to the implementer's view.

A failing check's raw output can quote test paths, test names, and lines
from test files; ``openfactory.reports`` is the filter that decides what
of it may reach the implementer's session — the failure class and, at
most, the non-test source paths and lines. Everything else is dropped,
and a line that cannot be classified is dropped too: the filter fails
closed, because a wrong silence is recoverable and a leaked test is not.
"""

from __future__ import annotations

from pathlib import Path

from openfactory.layout import load_layout
from openfactory.paths import MANIFEST_NAME
from openfactory.reports import sanitize_report


def _workspace(tmp_path: Path) -> Path:
    """A conforming demo workspace whose checks may fail against it."""
    root = tmp_path / "repo"
    (root / "src" / "demo").mkdir(parents=True)
    (root / "tests").mkdir(parents=True)
    (root / MANIFEST_NAME).write_text(
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  demo:\n"
        "    path: src/demo\n"
        "    tests:\n"
        "      - tests/**\n"
        "      - src/demo/**/*_test.go\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("the repository readme\n", encoding="utf-8")
    (root / "src" / "demo" / "app.py").write_text("APP = 1\n", encoding="utf-8")
    (root / "src" / "demo" / "util.py").write_text("UTIL = 2\n", encoding="utf-8")
    (root / "tests" / "test_app.py").write_text(
        "from demo.app import APP\n", encoding="utf-8"
    )
    load_layout(root)
    return root


def test_source_findings_survive_and_nothing_else_does(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    report = (
        'Check "ruff-lint" failed:\n'
        "src/demo/app.py:42:5: E501 line too long (97 > 100)\n"
        'File "src/demo/util.py", line 7, in describe\n'
        "README mentions nothing here\n"
        "1 error would be fixed\n"
        "\n"
        'Check "pytest" failed:\n'
        "FAILED tests/test_app.py::test_app - AssertionError: assert False\n"
        "tests/test_app.py:10: AssertionError\n"
        "assert \"OpenFactory\" in describe()\n"
        "2 passed, 1 failed in 0.01s\n"
    )

    sanitized = sanitize_report(report, root)

    # The failure class and the source references — nothing else.
    assert sanitized == (
        'Check "ruff-lint" failed.\n'
        "- src/demo/app.py:42\n"
        "- src/demo/util.py:7\n"
        "\n"
        'Check "pytest" failed.\n'
        "No source finding survived the filter."
    )
    # Not one test path, test name, or raw output line crossed.
    assert "tests/test_app.py" not in sanitized
    assert "test_app" not in sanitized
    assert "E501" not in sanitized
    assert "assert False" not in sanitized
    assert "2 passed" not in sanitized


def test_a_line_naming_a_test_path_takes_nothing_with_it(tmp_path: Path) -> None:
    """A line that names a test path is dropped whole, source beside it too."""
    root = _workspace(tmp_path)
    report = (
        'Check "mixed" failed:\n'
        "mismatch between tests/test_app.py and src/demo/app.py\n"
        "src/demo/app.py:1:1: F401 unused import\n"
    )

    sanitized = sanitize_report(report, root)

    assert sanitized == (
        'Check "mixed" failed.\n- src/demo/app.py:1'
    )


def test_unclassifiable_references_fail_closed(tmp_path: Path) -> None:
    """A path that is not a workspace file is raw output, and is dropped."""
    root = _workspace(tmp_path)
    report = (
        'Check "lint" failed:\n'
        "src/demo/ghost.py:1:1: E501 does not exist here\n"
        "vendor/lib/helper.py:3:1: E501 outside the workspace\n"
        "workspace/src/demo/app.py:9:1: an absolute-path echo\n"
        "app.py:1:1: single-segment names classify as nothing\n"
    )

    assert sanitize_report(report, root) == (
        'Check "lint" failed.\nNo source finding survived the filter.'
    )


def test_a_line_naming_a_source_file_yields_only_the_reference(tmp_path: Path) -> None:
    """The line's own words never cross — only its path (and line) do."""
    root = _workspace(tmp_path)
    report = (
        'Check "lint" failed:\n'
        "- src/demo/app.py a diff line, not a plain reference\n"
        "see also src/demo/util.py for the other half of the failure\n"
    )

    sanitized = sanitize_report(report, root)

    assert sanitized == (
        'Check "lint" failed.\n- src/demo/app.py\n- src/demo/util.py'
    )
    assert "diff line" not in sanitized
    assert "see also" not in sanitized


def test_a_truncated_report_fails_closed_on_the_partial_line(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    report = (
        'Check "late" failed:\n'
        "…ert \"OpenFactory\" in describe()\n"
        "src/demo/app.py:42:5: E501 line too long\n"
    )

    sanitized = sanitize_report(report, root)

    assert "src/demo/app.py:42" in sanitized
    assert "describe()" not in sanitized


def test_references_deduplicate_in_order_and_fold_past_the_cap(
    tmp_path: Path,
) -> None:
    root = _workspace(tmp_path)
    lines = [f"src/demo/app.py:{number}:1: E501" for number in range(1, 50)]
    lines += ["src/demo/app.py:1:1: E501 again"]
    report = 'Check "lint" failed:\n' + "\n".join(lines)

    sanitized = sanitize_report(report, root)

    body = sanitized.splitlines()[1:]
    assert body[0] == "- src/demo/app.py:1"
    assert "- src/demo/app.py:1" not in body[1:]
    assert len(body) == 41  # the cap plus the folding line
    assert body[-1] == "- … and 9 more"


def test_a_manifest_that_cannot_be_read_scrubs_every_path(tmp_path: Path) -> None:
    """Fail closed: without the contract nothing classifies, so no path crosses."""
    root = _workspace(tmp_path)
    (root / MANIFEST_NAME).write_text("apps: [\n", encoding="utf-8")
    report = (
        'Check "pytest" failed:\n'
        "FAILED tests/test_app.py::test_app - AssertionError\n"
        "src/demo/app.py:42:5: E501 line too long\n"
    )

    sanitized = sanitize_report(report, root)

    assert sanitized == (
        'Check "pytest" failed.\nNo source finding survived the filter.'
    )
    assert "src/demo/app.py" not in sanitized


def test_a_workspace_without_the_contract_has_nothing_to_hide(
    tmp_path: Path,
) -> None:
    """No manifest, no declared tests: the report crosses unreduced."""
    root = tmp_path / "bare"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_app.py").write_text("assert True\n", encoding="utf-8")
    report = 'Check "pytest" failed:\ntests/test_app.py:10: AssertionError\n'

    assert sanitize_report(report, root) == (
        'Check "pytest" failed.\n- tests/test_app.py:10'
    )
