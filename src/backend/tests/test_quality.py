"""The factory-owned quality gate: limits, configuration, report, and failures."""

import asyncio
import json
import re
import subprocess
from dataclasses import asdict, fields
from pathlib import Path

import pytest
from analyzer_scans import (
    Files,
    findings_in,
    limit_findings_in,
    without_source_rules,
    write_files,
)

from openfactory.config import Settings
from openfactory.factory_results import quality_result
from openfactory.quality import Finding, QualityGate, QualityOutcome, scan
from openfactory.sandbox import SandboxError, SandboxTimeout
from openfactory.sandbox.docker import SandboxResult


def _numbers(message: str) -> list[int]:
    return [int(number) for number in re.findall(r"\b\d+\b", message)]


def _says(message: str, measured: int, limit: int) -> None:
    """The message states the measured value and, as such, the limit."""
    assert sorted(_numbers(message)) == sorted([measured, limit]), message
    assert re.search(rf"limit\D*\b{limit}\b", message), message


def _complex(complexity: int, *, name: str = "tangled", marker: str = "") -> str:
    """A Python function with exactly the given cyclomatic complexity."""
    # Distinct literals on every line keep this from being a duplicate itself.
    branches = "".join(
        f"    if value > {100 + i}:\n        value -= {500 + i}\n" for i in range(complexity - 1)
    )
    return f"def {name}(value):\n{marker}{branches}    return value\n"


def _long(lines: int) -> str:
    """A function of `lines` non-comment lines, padded with comments and blanks."""
    body = "".join(
        f"    # note {i}\n\n    name_{i} = {1000 + i}\n" for i in range(lines - 1)
    )
    return f"def lengthy():\n{body}"


def _block(identifiers: int, *, extra: str = "") -> str:
    """`[a,b,...]` without blanks: 2 * identifiers + 1 tokens, plus `extra`."""
    names = [f"item{i}" for i in range(identifiers)]
    rows = [",".join(names[i : i + 4]) for i in range(0, identifiers, 4)]
    return "[" + ",\n".join(rows) + "]" + extra


def _duplicate(block: str, *, before: str = "", after: str = "") -> Files:
    """Two files that share nothing but the block, on line 2 without `before`."""
    return {
        name: f"head{tag}\n{before}{block}\n{after}tail{tag}\n"
        for name, tag in (("one.js", "Alpha"), ("two.js", "Beta"))
    }


# ── limits ──────────────────────────────────────────────────────────────────


def test_complexity_above_ten_is_a_finding() -> None:
    (finding,) = limit_findings_in({"src/app.py": "# one\n# two\n\n" + _complex(11)})

    assert (finding.file, finding.line) == ("src/app.py", 4)
    assert finding.rule == "complexity"
    _says(finding.message, 11, 10)


def test_complexity_of_ten_passes() -> None:
    assert limit_findings_in({"app.py": _complex(10)}) == []


def test_a_function_of_50_lines_passes() -> None:
    assert limit_findings_in({"app.py": _long(50)}) == []


def test_a_function_of_51_lines_is_a_finding_and_comments_do_not_count() -> None:
    (finding,) = limit_findings_in({"app.py": _long(51)})

    assert finding.rule == "function-length"
    _says(finding.message, 51, 50)


def test_five_parameters_pass() -> None:
    assert limit_findings_in({"app.py": "def wide(a, b, c, d, e):\n    return a\n"}) == []


def test_six_parameters_are_a_finding() -> None:
    (finding,) = limit_findings_in({"app.py": "def wide(a, b, c, d, e, f):\n    return a\n"})

    assert finding.rule == "parameters"
    _says(finding.message, 6, 5)


def _statements(count: int) -> str:
    return "".join(f"  use({1000 + i});\n" for i in range(count))


@pytest.mark.parametrize("suffix", ["ts", "tsx"])
@pytest.mark.parametrize(
    "opening",
    [
        "function lengthy(raw: string): { rows: string }[] {\n",
        "function lengthy() {\n  const kinds = entries.map((entry) => entry.kind);\n",
    ],
    ids=["object-return-type", "arrow-callback"],
)
def test_a_long_typescript_function_is_found_where_it_stands(suffix: str, opening: str) -> None:
    (finding,) = limit_findings_in(
        {f"app.{suffix}": f"start();\n\n{opening}{_statements(60)}}}\n"}
    )

    assert (finding.rule, finding.line) == ("function-length", 3)
    assert finding.code.startswith("function lengthy(")


@pytest.mark.parametrize("suffix", ["ts", "tsx"])
def test_typescript_code_outside_functions_is_no_function(suffix: str) -> None:
    short = "function kinds() {\n  const all = entries.map((entry) => entry.kind);\n  use(all);\n}\n"

    assert limit_findings_in({f"app.{suffix}": short + _statements(60)}) == []


def test_duplicated_block_of_49_tokens_passes() -> None:
    assert limit_findings_in(_duplicate(_block(24))) == []


def test_duplicated_block_of_50_tokens_fails_in_untouched_files(tmp_path: Path) -> None:
    write_files(tmp_path, _duplicate(_block(24, extra=";")))
    for command in (["init", "--quiet"], ["add", "."], ["commit", "--quiet", "-m", "base"]):
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", *command],
            cwd=tmp_path,
            check=True,
            timeout=30,
        )
    # The only change of the "run" is elsewhere.
    write_files(tmp_path, {"new.py": "VALUE = 1\n"})

    with without_source_rules():
        findings = scan(tmp_path)

    assert findings, "a 50-token duplicate must fail the gate"
    assert {f.file for f in findings} <= {"one.js", "two.js"}
    assert all(f.line == 2 for f in findings)
    assert {f.rule for f in findings} == {"duplication"}
    for finding in findings:
        assert 50 in _numbers(finding.message)
        assert len([n for n in _numbers(finding.message) if n >= 50]) >= 2


def test_a_duplication_message_says_how_long_the_block_is() -> None:
    findings = limit_findings_in(_duplicate(_block(40)))

    assert findings
    for finding in findings:
        assert 50 in _numbers(finding.message)
        assert max(_numbers(finding.message)) >= 81


# ── configuration is the factory's ──────────────────────────────────────────


@pytest.mark.parametrize("marker", ["    #lizard forgives\n", "    # lizard forgives\n"])
def test_lizard_suppression_marker_has_no_effect(marker: str) -> None:
    (finding,) = limit_findings_in({"app.py": _complex(11, marker=marker)})

    _says(finding.message, 11, 10)


def test_jscpd_suppression_marker_has_no_effect() -> None:
    hidden = _duplicate(
        _block(40), before="/* jscpd:ignore-start */\n", after="/* jscpd:ignore-end */\n"
    )

    assert "duplication" in {finding.rule for finding in limit_findings_in(hidden)}


def test_project_configuration_cannot_relax_the_limits() -> None:
    relaxed = '{"minTokens": 10000, "minLines": 10000, "threshold": 100, "ignore": ["**/*"]}'
    configuration = {
        ".jscpd.json": relaxed,
        "package.json": f'{{"name": "p", "jscpd": {relaxed}}}\n',
        "whitelizard.txt": "tangled\napp.py:tangled\n",
    }

    findings = findings_in({**configuration, "app.py": _complex(11), **_duplicate(_block(40))})

    assert {finding.rule for finding in findings} == {"complexity", "duplication"}


# ── findings ────────────────────────────────────────────────────────────────


def test_a_test_file_is_scanned_like_any_other() -> None:
    findings = limit_findings_in({"tests/test_app.py": _complex(11, name="test_tangled")})

    assert [finding.file for finding in findings] == ["tests/test_app.py"]


def test_a_finding_carries_everything_needed_to_fix_it() -> None:
    (finding,) = limit_findings_in({"app.py": _complex(11)})

    assert finding.analyzer.strip()
    assert finding.rule.strip()
    assert finding.file == "app.py"
    assert finding.line == 1
    assert "tangled" in finding.code
    _says(finding.message, 11, 10)
    assert finding.fix.strip()


def test_a_finding_has_a_message_and_no_numeric_fields() -> None:
    (finding,) = limit_findings_in({"app.py": _complex(14)})

    assert {field.name for field in fields(finding)} == {
        "analyzer", "rule", "file", "line", "code", "message", "fix", "fingerprint"
    }
    assert finding.rule == "complexity"
    _says(finding.message, 14, 10)


# ── the gate ────────────────────────────────────────────────────────────────


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        agents_dir=tmp_path / "agents",
        workspaces_dir=tmp_path / "workspaces",
    )


class _Sandbox:
    """Stands in for DockerSandbox: one scripted answer to every container."""

    def __init__(self, answer: SandboxResult | Exception) -> None:
        self.answer = answer
        self.images_run: list[str] = []
        self.mounts: list[Path] = []
        self.seen: set[str] = set()

    async def image_id(self, image: str) -> str:  # noqa: ARG002
        return "sha256:quality"

    async def run(self, workspace, command, **kwargs):  # noqa: ARG002
        mount = Path(workspace)
        self.mounts.append(mount)
        self.images_run.append(kwargs.get("image") or "")
        self.seen |= {p.relative_to(mount).as_posix() for p in mount.rglob("*") if p.is_file()}
        # An analyzer that writes all over whatever it was given.
        if (mount / "app.py").exists():
            (mount / "app.py").write_text("rewritten\n", encoding="utf-8")
        (mount / "tests" / "test_app.py").unlink(missing_ok=True)
        (mount / "junk.json").write_text("{}", encoding="utf-8")
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class _ViewSandbox(_Sandbox):
    """Answers like the analyzer: a finding only where the file it names lies."""

    def __init__(self, answer: SandboxResult, file: str = "app.py") -> None:
        super().__init__(answer)
        self.file = file

    async def run(self, workspace, command, **kwargs):
        if (Path(workspace) / self.file).exists():
            return await super().run(workspace, command, **kwargs)
        return SandboxResult(0, '{"findings": []}', "", [])


async def _note(*args, **kwargs) -> None:  # noqa: ARG001
    return None


@pytest.mark.parametrize(
    "answer",
    [
        SandboxResult(2, "", "Traceback: analyzer crashed\n", []),
        SandboxResult(2, '{"findings": []}', "analyzer crashed at the end\n", []),
        SandboxResult(0, "", "", []),
        SandboxResult(0, "this is not a result {", "", []),
        SandboxResult(125, "", "docker: no such image\n", []),
        SandboxError("docker was not found"),
        SandboxTimeout("job exceeded the sandbox timeout"),
    ],
    ids=["crash", "crash-after-output", "no-output", "garbage", "docker", "no-docker", "timeout"],
)
async def test_an_analyzer_that_cannot_answer_never_passes(tmp_path: Path, answer) -> None:
    workspace = tmp_path / "ws"
    write_files(workspace, {"other.py": "VALUE = 1\n"})

    outcome = await QualityGate(_settings(tmp_path), sandbox=_Sandbox(answer)).run(
        workspace, run_id="run_x", note=_note
    )

    assert outcome.passed is False
    assert outcome.unavailable is True


async def test_analyzers_work_on_a_copy_of_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    git_init = await asyncio.create_subprocess_exec("git", "init", "--quiet", cwd=workspace)
    assert await git_init.wait() == 0
    write_files(workspace, {"app.py": "VALUE = 1\n"})
    write_files(workspace, {"tests/test_app.py": "EXPECTED = 1\n"})

    def snapshot() -> dict[str, bytes]:
        return {
            p.relative_to(workspace).as_posix(): p.read_bytes()
            for p in workspace.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(workspace).parts
        }

    before = snapshot()
    sandbox = _Sandbox(SandboxResult(0, '{"findings": []}', "", []))

    await QualityGate(_settings(tmp_path), sandbox=sandbox).run(
        workspace, run_id="run_x", note=_note
    )

    assert sandbox.mounts, "the analyzers never ran"
    assert all("openfactory-quality" in image for image in sandbox.images_run)
    assert {"app.py", "tests/test_app.py"} <= sandbox.seen
    assert snapshot() == before
    assert not any(mount.exists() for mount in sandbox.mounts)


# ── reading an analyzer's answer ────────────────────────────────────────────

_COMMON = {
    "analyzer": "lizard",
    "rule": "complexity",
    "file": "app.py",
    "line": 3,
    "code": "def tangled(value):",
    "fix": "Split the function.",
    "fingerprint": "f1",
}
_CURRENT = {**_COMMON, "message": "Complexity is 14, the limit is 10."}
_EARLIER = {**_COMMON, "measured": 14, "required": 10}


def _answer(*items: dict) -> str:
    return json.dumps({"findings": list(items)})


async def _outcome_of_answer(tmp_path: Path, answer: str, file: str = "app.py") -> QualityOutcome:
    """What the gate makes of this answer about a project of one file."""
    workspace = write_files(tmp_path / "ws", {file: "VALUE = 1\n"})
    sandbox = _ViewSandbox(SandboxResult(0, answer, "", []), file)
    return await QualityGate(_settings(tmp_path), sandbox=sandbox).run(
        workspace, run_id="run_x", note=_note
    )


async def test_an_answer_in_the_current_format_is_read(tmp_path: Path) -> None:
    outcome = await _outcome_of_answer(tmp_path, _answer(_CURRENT))

    assert outcome.findings == [Finding(**_CURRENT)]


async def test_an_answer_in_the_earlier_format_is_still_read(tmp_path: Path) -> None:
    outcome = await _outcome_of_answer(tmp_path, _answer(_EARLIER))

    (finding,) = outcome.findings
    assert {name: getattr(finding, name) for name in _COMMON} == _COMMON
    _says(finding.message, 14, 10)


def _without(item: dict, name: str) -> dict:
    return {key: value for key, value in item.items() if key != name}


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param("{}", id="no-findings"),
        pytest.param(_answer({**_CURRENT, "severity": "low"}), id="unknown"),
        pytest.param(_answer({**_EARLIER, "severity": "low"}), id="earlier-unknown"),
        pytest.param(_answer(_without(_CURRENT, "message")), id="no-message"),
        pytest.param(_answer(_without(_CURRENT, "fix")), id="no-fix"),
        pytest.param(_answer(_without(_EARLIER, "required")), id="earlier-no-limit"),
        pytest.param(_answer(_without(_EARLIER, "line")), id="earlier-no-line"),
        pytest.param(_answer({**_CURRENT, "line": "3"}), id="line-is-text"),
    ],
)
async def test_an_incomplete_or_unknown_answer_is_refused(tmp_path: Path, answer: str) -> None:
    outcome = await _outcome_of_answer(tmp_path, answer)

    assert outcome.unavailable is True
    assert "unreadable output" in outcome.error


@pytest.mark.parametrize("item", [_CURRENT, _EARLIER], ids=["current", "earlier"])
async def test_a_finding_in_a_file_that_was_not_scanned_is_refused(
    tmp_path: Path, item: dict
) -> None:
    outcome = await _outcome_of_answer(tmp_path, _answer(item), file="other.py")

    assert outcome.unavailable is True
    assert "app.py" in outcome.error


# ── languages without rules ─────────────────────────────────────────────────

_RULED = ("app.py", "web/a.js", "web/b.jsx", "web/c.ts", "web/d.tsx")
_VERDICTS = pytest.mark.parametrize("failing", [False, True], ids=["passes", "fails"])


async def _outcome_of(tmp_path: Path, names: tuple[str, ...], failing: bool) -> QualityOutcome:
    """The gate's outcome for a project of these files, with or without a finding."""
    workspace = tmp_path / "ws"
    for name in names:
        write_files(workspace, {name: "\n"})
    findings = [asdict(_finding("app.py", 0))] if failing else []
    answer = SandboxResult(0, json.dumps({"findings": findings}), "", [])
    gate = QualityGate(_settings(tmp_path), sandbox=_ViewSandbox(answer))
    return await gate.run(workspace, run_id="run_x", note=_note)


@_VERDICTS
async def test_a_language_without_rules_is_named(tmp_path: Path, failing: bool) -> None:
    outcome = await _outcome_of(tmp_path, (*_RULED, "cmd/main.go"), failing)

    result = quality_result(1, outcome)

    assert outcome.unruled_languages == ["Go"]
    assert result.status == ("failed" if failing else "ok")
    assert any(line.endswith(". No source rules for: Go") for line in result.summary)


@_VERDICTS
async def test_languages_with_rules_are_not_named(tmp_path: Path, failing: bool) -> None:
    outcome = await _outcome_of(tmp_path, _RULED, failing)

    result = quality_result(1, outcome)

    assert outcome.unruled_languages == []
    assert result.status == ("failed" if failing else "ok")
    assert not any("No source rules" in line for line in result.summary)


# ── tests and source apart ──────────────────────────────────────────────────

_MANIFEST = """apiVersion: openfactory/v1
apps:
  shop:
    path: src/shop
    tests:
      - src/shop/**/*.test.js
"""


class _ScanningSandbox:
    """Runs the real scanner for the limits over whatever is mounted, without a container."""

    def __init__(self, *, broken_call: int | None = None) -> None:
        self.broken_call = broken_call
        self.calls = 0

    async def run(self, workspace, command, **kwargs):  # noqa: ARG002
        self.calls += 1
        if self.calls == self.broken_call:
            return SandboxResult(2, "", "analyzer crashed\n", [])
        with without_source_rules():
            findings = [asdict(finding) for finding in scan(Path(workspace))]
        return SandboxResult(0, json.dumps({"findings": findings}), "", [])


async def _judge(
    tmp_path: Path, names: list[str], sandbox: _ScanningSandbox | None = None
) -> QualityOutcome:
    """The gate's outcome for a project whose named files share one block."""
    workspace = tmp_path / "ws"
    write_files(workspace, {"openfactory.yaml": _MANIFEST})
    for index, name in enumerate(names):
        write_files(workspace, {f"src/shop/{name}": f"head{index}\n{_block(40)}\ntail{index}\n"})
    gate = QualityGate(_settings(tmp_path), sandbox=sandbox or _ScanningSandbox())
    return await gate.run(workspace, run_id="run_x", note=_note)


async def test_a_test_may_repeat_the_source(tmp_path: Path) -> None:
    outcome = await _judge(tmp_path, ["cart.js", "cart.test.js"])

    assert outcome.passed, outcome.findings


@pytest.mark.parametrize(
    ("names", "repeated"),
    [
        (["a.js", "b.js"], {"a.js", "b.js"}),
        (["a.test.js", "b.test.js"], {"a.test.js", "b.test.js"}),
        # One scan of everything can pair each test with the source alone, and
        # the tests' own duplicate would go unseen.
        (["a.test.js", "b.test.js", "c.js"], {"a.test.js", "b.test.js"}),
        (["a.js", "b.test.js", "c.test.js"], {"b.test.js", "c.test.js"}),
    ],
)
async def test_a_duplicate_within_one_view_names_its_other_place(
    tmp_path: Path, names: list[str], repeated: set[str]
) -> None:
    outcome = await _judge(tmp_path, names)

    assert not outcome.unavailable, outcome.error
    places = {f"src/shop/{name}" for name in repeated}
    assert {finding.file for finding in outcome.findings} == places
    for finding in outcome.findings:
        (other,) = places - {finding.file}
        assert f"{other}:2" in finding.fix


def _finding(file: str, index: int) -> Finding:
    return Finding(
        analyzer="lizard",
        rule="complexity",
        file=file,
        line=index + 1,
        code=f"def marker_{index}_(value):",
        message="Complexity is 11, the limit is 10.",
        fix="Split the function.",
        fingerprint=f"marker-{index}",
    )


async def test_files_of_one_name_are_told_apart_by_their_full_paths(tmp_path: Path) -> None:
    outcome = await _judge(tmp_path, ["cart/index.js", "order/index.js"])

    places = {"src/shop/cart/index.js", "src/shop/order/index.js"}
    assert {finding.file for finding in outcome.findings} == places
    named = " ".join(finding.fix for finding in outcome.findings)
    assert set(re.findall(r"\S*index\.js(?=:)", named)) == places


@pytest.mark.parametrize("file", ["index.js", "/workspace/src/shop/index.js", "./src/shop/index.js"])
async def test_a_finding_without_the_full_path_is_refused(tmp_path: Path, file: str) -> None:
    workspace = tmp_path / "ws"
    write_files(workspace, {"src/shop/index.js": "VALUE\n"})
    answer = json.dumps({"findings": [asdict(_finding(file, 0))]})

    outcome = await QualityGate(
        _settings(tmp_path), sandbox=_Sandbox(SandboxResult(0, answer, "", []))
    ).run(workspace, run_id="run_x", note=_note)

    assert outcome.unavailable is True
    assert file in outcome.error


@pytest.mark.parametrize("broken_call", [1, 2])
async def test_half_a_result_never_counts(tmp_path: Path, broken_call: int) -> None:
    sandbox = _ScanningSandbox(broken_call=broken_call)

    outcome = await _judge(tmp_path, ["a.js", "b.js", "a.test.js", "b.test.js"], sandbox)

    assert outcome.unavailable is True
    assert outcome.passed is False
    assert outcome.findings == []


# ── the image ───────────────────────────────────────────────────────────────

_REPO = Path(__file__).parents[3]
_LOCKS = _REPO / "src" / "backend" / "analyzers"


def test_every_analyzer_package_is_locked_by_checksum() -> None:
    """The build refuses whatever is not locked, so nothing may escape the lock."""
    requirements = (_LOCKS / "requirements.txt").read_text(encoding="utf-8")
    pinned = re.findall(r"^(\S+)==\S+ \\\n    --hash=sha256:[0-9a-f]{64}$", requirements, re.MULTILINE)
    named = re.findall(r"^([a-z][\w-]*)", requirements, re.MULTILINE)
    assert pinned == named == ["lizard", "pathspec", "pygments"]

    packages = json.loads((_LOCKS / "package-lock.json").read_text(encoding="utf-8"))["packages"]
    installed = {name: entry for name, entry in packages.items() if name}
    assert "node_modules/jscpd" in installed
    for name, entry in installed.items():
        assert entry["integrity"].startswith("sha512-"), name

    dockerfile = (_REPO / "docker" / "quality" / "Dockerfile").read_text(encoding="utf-8")
    assert "--require-hashes -r /opt/analyzers/requirements.txt" in dockerfile
    assert "npm ci " in dockerfile
    assert "npm install" not in dockerfile
