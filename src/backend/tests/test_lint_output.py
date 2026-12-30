"""Findings in what the common linters and compilers print."""

from pathlib import Path

import pytest

from openfactory.lint_output import CodeFinding, read_findings

OUTPUTS = {
    "ruff": (
        "F401 [*] `os` imported but unused\n --> a.py:1:8\n  |\n1 | import os\n  |        ^^\n  |\n"
        "help: Remove unused import: `os`\n\nFound 1 error.\n",
        ("F401 [*] `os` imported but unused", "F401"),
    ),
    "ruff concise": ("a.py:1:8: F401 `os` imported but unused\n", ("F401 `os` imported but unused", "F401")),
    "mypy": (
        "a.py:1: error: Incompatible types  [assignment]\na.py:1: note: See the docs\nFound 1 error in 1 file\n",
        ("error: Incompatible types  [assignment]", "assignment"),
    ),
    "pyright": (
        "/workspace/app/a.py\n  /workspace/app/a.py:1:8 - error: Not found (reportMissingImports)\n"
        "1 error, 0 warnings\n",
        ("error: Not found (reportMissingImports)", "reportMissingImports"),
    ),
    "tsc": ("a.py(1,8): error TS2304: Cannot find name 'x'.\n", ("error TS2304: Cannot find name 'x'.", "TS2304")),
    "eslint": (
        "\n/workspace/app/a.py\n  1:8  error    'x' is not defined  no-undef\n  2:1  warning  Odd  no-odd\n\n"
        "✖ 2 problems (1 error, 1 warning)\n",
        ("error    'x' is not defined  no-undef", "no-undef"),
    ),
    "biome": (
        "a.py:1:8 lint/style/useConst  FIXABLE  ━━━━━\n\n  \u00d7 This let is never changed.\n\n  > 1 │ let x\n",
        ("This let is never changed.", "lint/style/useConst"),
    ),
    "staticcheck": ("a.py:1:8: this value is never used (SA4006)\n", ("this value is never used (SA4006)", "SA4006")),
    "go vet": (
        "# example.com/app\n./a.py:1:8: result of Sprintf call not used\n",
        ("result of Sprintf call not used", None),
    ),
    "clippy": (
        "error: unneeded `return` statement\n --> a.py:1:8\n  |\nnote: the lint level is here\n --> a.py:9:1\n\n"
        "error: could not compile `app` due to 1 previous error\n",
        ("error: unneeded `return` statement", None),
    ),
    "rustc": ("error[E0308]: mismatched types\n --> a.py:1:8\n", ("error[E0308]: mismatched types", "E0308")),
    "gcc": (
        "a.py: In function 'main':\na.py:1:8: warning: unused\na.py:1:8: error: 'x' undeclared\n",
        ("error: 'x' undeclared", None),
    ),
}


@pytest.fixture
def app(tmp_path: Path) -> Path:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "a.py").write_text("import os\n", encoding="utf-8")
    return tmp_path / "app"


@pytest.mark.parametrize("tool", OUTPUTS)
def test_a_tools_finding_is_read_as_it_was_printed(app: Path, tool: str) -> None:
    output, (message, rule) = OUTPUTS[tool]
    assert read_findings(output, app.parent, app) == [CodeFinding("app/a.py", 1, message, rule)]


def test_warnings_count_when_nothing_is_worse(app: Path) -> None:
    (found,) = read_findings("a.py:1:8: warning: unused\n", app.parent, app)
    assert found.message == "warning: unused"


def test_only_files_of_the_project_are_named(app: Path) -> None:
    (app.parent.parent / "outside.py").write_text("x\n", encoding="utf-8")
    output = (
        "gone.py:1:1: E1 no such file\n../../outside.py:1:1: E1 outside\n"
        "/etc/passwd:1:1: E1 elsewhere\nserver at localhost:80: refused\n12:30:01: started\n"
        "a.py:3:1: E1 found\na.py:3:1: E1 found\n"
    )
    assert read_findings(output, app.parent, app) == [CodeFinding("app/a.py", 3, "E1 found", "E1")]
