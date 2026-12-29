"""The factory-owned quality gate: limits, configuration, report, and failures."""

import asyncio
import json
import re
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from openfactory.config import Settings
from openfactory.quality import Finding, QualityGate, QualityOutcome, scan
from openfactory.sandbox import SandboxError, SandboxTimeout
from openfactory.sandbox.docker import SandboxResult


def _write(root: Path, name: str, content: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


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


def _duplicate(root: Path, block: str, *, before: str = "", after: str = "") -> None:
    for name, tag in (("one.js", "Alpha"), ("two.js", "Beta")):
        _write(root, name, f"head{tag}\n{before}{block}\n{after}tail{tag}\n")


# ── limits ──────────────────────────────────────────────────────────────────


def test_complexity_above_ten_is_a_finding(tmp_path: Path) -> None:
    _write(tmp_path, "src/app.py", "# one\n# two\n\n" + _complex(11))

    (finding,) = scan(tmp_path)

    assert (finding.file, finding.line) == ("src/app.py", 4)
    assert (finding.measured, finding.required) == (11, 10)


def test_complexity_of_ten_passes(tmp_path: Path) -> None:
    _write(tmp_path, "app.py", _complex(10))

    assert scan(tmp_path) == []


@pytest.mark.parametrize(("lines", "measured"), [(50, []), (51, [(51, 50)])])
def test_function_length_limit_counts_non_comment_lines(
    tmp_path: Path, lines: int, measured: list
) -> None:
    _write(tmp_path, "app.py", _long(lines))

    assert [(f.measured, f.required) for f in scan(tmp_path)] == measured


@pytest.mark.parametrize(("count", "measured"), [(5, []), (6, [(6, 5)])])
def test_parameter_limit(tmp_path: Path, count: int, measured: list) -> None:
    params = ", ".join(f"p{i}" for i in range(count))
    _write(tmp_path, "app.py", f"def wide({params}):\n    return p0\n")

    assert [(f.measured, f.required) for f in scan(tmp_path)] == measured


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
def test_a_long_typescript_function_is_found_where_it_stands(
    tmp_path: Path, suffix: str, opening: str
) -> None:
    _write(tmp_path, f"app.{suffix}", f"start();\n\n{opening}{_statements(60)}}}\n")

    (finding,) = scan(tmp_path)

    assert (finding.rule, finding.line) == ("function-length", 3)
    assert finding.code.startswith("function lengthy(")


@pytest.mark.parametrize("suffix", ["ts", "tsx"])
def test_typescript_code_outside_functions_is_no_function(tmp_path: Path, suffix: str) -> None:
    short = "function kinds() {\n  const all = entries.map((entry) => entry.kind);\n  use(all);\n}\n"
    _write(tmp_path, f"app.{suffix}", short + _statements(60))

    assert scan(tmp_path) == []


def test_duplicated_block_of_49_tokens_passes(tmp_path: Path) -> None:
    _duplicate(tmp_path, _block(24))

    assert scan(tmp_path) == []


def test_duplicated_block_of_50_tokens_fails_in_untouched_files(tmp_path: Path) -> None:
    _duplicate(tmp_path, _block(24, extra=";"))
    for command in (
        ["init", "--quiet"],
        ["add", "."],
        ["commit", "--quiet", "-m", "base"],
    ):
        subprocess.run(
            ["git", "-c", "user.name=T", "-c", "user.email=t@example.test", *command],
            cwd=tmp_path,
            check=True,
        )
    # The only change of the "run" is elsewhere.
    _write(tmp_path, "new.py", "VALUE = 1\n")

    findings = scan(tmp_path)

    assert findings, "a 50-token duplicate must fail the gate"
    assert {f.file for f in findings} <= {"one.js", "two.js"}
    assert all(f.line == 2 for f in findings)
    assert all(f.required == 50 and f.measured >= 50 for f in findings)


# ── configuration is the factory's ──────────────────────────────────────────


@pytest.mark.parametrize("marker", ["    #lizard forgives\n", "    # lizard forgives\n"])
def test_lizard_suppression_marker_has_no_effect(tmp_path: Path, marker: str) -> None:
    _write(tmp_path, "app.py", _complex(11, marker=marker))

    assert [(f.measured, f.required) for f in scan(tmp_path)] == [(11, 10)]


def test_jscpd_suppression_marker_has_no_effect(tmp_path: Path) -> None:
    _duplicate(
        tmp_path,
        _block(40),
        before="/* jscpd:ignore-start */\n",
        after="/* jscpd:ignore-end */\n",
    )

    assert any(f.required == 50 for f in scan(tmp_path))


def test_project_configuration_cannot_relax_the_limits(tmp_path: Path) -> None:
    relaxed = '{"minTokens": 10000, "minLines": 10000, "threshold": 100, "ignore": ["**/*"]}'
    _write(tmp_path, ".jscpd.json", relaxed)
    _write(tmp_path, "package.json", f'{{"name": "p", "jscpd": {relaxed}}}\n')
    _write(tmp_path, "whitelizard.txt", "tangled\napp.py:tangled\n")
    _write(tmp_path, "app.py", _complex(11))
    _duplicate(tmp_path, _block(40))

    required = {f.required for f in scan(tmp_path)}

    assert required == {10, 50}


# ── findings ────────────────────────────────────────────────────────────────


def test_a_test_file_is_scanned_like_any_other(tmp_path: Path) -> None:
    _write(tmp_path, "tests/test_app.py", _complex(11, name="test_tangled"))

    assert [f.file for f in scan(tmp_path)] == ["tests/test_app.py"]


def test_a_finding_carries_everything_needed_to_fix_it(tmp_path: Path) -> None:
    _write(tmp_path, "app.py", _complex(11))

    (finding,) = scan(tmp_path)

    assert finding.analyzer.strip()
    assert finding.rule.strip()
    assert finding.file == "app.py"
    assert finding.line == 1
    assert "tangled" in finding.code
    assert (finding.measured, finding.required) == (11, 10)
    assert finding.fix.strip()


# ── report ──────────────────────────────────────────────────────────────────


def _finding(file: str, index: int) -> Finding:
    return Finding(
        analyzer="lizard",
        rule="complexity",
        file=file,
        line=index + 1,
        code=f"def marker_{index}_(value):",
        measured=11,
        required=10,
        fix="Split the function.",
    )


def _listed(report: str) -> list[int]:
    return list(dict.fromkeys(int(n) for n in re.findall(r"marker_(\d+)_", report)))


def test_a_large_report_is_bounded_counts_everything_and_keeps_the_whole() -> None:
    findings = [_finding("lib/alpha.py", i) for i in range(1203)]
    findings += [_finding("lib/beta.py", i) for i in range(1203, 2000)]

    outcome = QualityOutcome(findings)

    report = outcome.report
    listed = len(_listed(report))
    omitted = 2000 - listed
    assert outcome.passed is False
    assert 0 < listed < 2000
    # The checks report's 2000 and 6000 character limits do not apply.
    assert len(report) > 6000
    assert re.search(r"\b2000\b", report)
    for file, count in (("lib/alpha.py", 1203), ("lib/beta.py", 797)):
        assert re.search(rf"{re.escape(file)}[^\n]*\b{count}\b|\b{count}\b[^\n]*{file}", report)
    assert re.search(
        rf"\b{omitted}\b[^\n]*omitted|omitted[^\n]*\b{omitted}\b", report, re.IGNORECASE
    )
    assert _listed(outcome.full_report) == list(range(2000))


def test_the_report_groups_findings_by_file() -> None:
    findings = [_finding("a.py" if i % 2 == 0 else "b.py", i) for i in range(6)]

    order = _listed(QualityOutcome(findings).report)

    assert sorted(order) == list(range(6))
    parities = [index % 2 for index in order]
    assert parities in ([0, 0, 0, 1, 1, 1], [1, 1, 1, 0, 0, 0])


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


async def _emit(*args, **kwargs) -> None:  # noqa: ARG001
    return None


@pytest.mark.parametrize(
    "answer",
    [
        SandboxResult(2, "", "Traceback: analyzer crashed\n", []),
        SandboxResult(0, "", "", []),
        SandboxResult(0, "this is not a result {", "", []),
        SandboxResult(125, "", "docker: no such image\n", []),
        SandboxError("docker was not found"),
        SandboxTimeout("job exceeded the sandbox timeout"),
    ],
    ids=["crash", "no-output", "garbage", "docker", "no-docker", "timeout"],
)
async def test_an_analyzer_that_cannot_answer_never_passes(tmp_path: Path, answer) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write(workspace, "other.py", "VALUE = 1\n")

    outcome = await QualityGate(_settings(tmp_path), sandbox=_Sandbox(answer)).run(
        workspace, run_id="run_x", emit=_emit
    )

    assert outcome.passed is False
    assert outcome.unavailable is True


async def test_analyzers_work_on_a_copy_of_the_workspace(tmp_path: Path) -> None:
    workspace = tmp_path / "ws"
    workspace.mkdir()
    git_init = await asyncio.create_subprocess_exec("git", "init", "--quiet", cwd=workspace)
    assert await git_init.wait() == 0
    _write(workspace, "app.py", "VALUE = 1\n")
    _write(workspace, "tests/test_app.py", "EXPECTED = 1\n")

    def snapshot() -> dict[str, bytes]:
        return {
            p.relative_to(workspace).as_posix(): p.read_bytes()
            for p in workspace.rglob("*")
            if p.is_file() and ".git" not in p.relative_to(workspace).parts
        }

    before = snapshot()
    sandbox = _Sandbox(SandboxResult(0, '{"findings": []}', "", []))

    await QualityGate(_settings(tmp_path), sandbox=sandbox).run(
        workspace, run_id="run_x", emit=_emit
    )

    assert sandbox.mounts, "the analyzers never ran"
    assert all("openfactory-quality" in image for image in sandbox.images_run)
    assert {"app.py", "tests/test_app.py"} <= sandbox.seen
    assert snapshot() == before
    assert not any(mount.exists() for mount in sandbox.mounts)


# ── tests and source apart ──────────────────────────────────────────────────

_MANIFEST = """apiVersion: openfactory/v1
apps:
  shop:
    path: src/shop
    tests:
      - src/shop/**/*.test.js
"""


class _ScanningSandbox:
    """Runs the real scanner over whatever is mounted, without a container."""

    def __init__(self, *, broken_call: int | None = None) -> None:
        self.broken_call = broken_call
        self.calls = 0

    async def run(self, workspace, command, **kwargs):  # noqa: ARG002
        self.calls += 1
        if self.calls == self.broken_call:
            return SandboxResult(2, "", "analyzer crashed\n", [])
        findings = [asdict(finding) for finding in scan(Path(workspace))]
        return SandboxResult(0, json.dumps({"findings": findings}), "", [])


async def _judge(
    tmp_path: Path, names: list[str], sandbox: _ScanningSandbox | None = None
) -> QualityOutcome:
    """The gate's outcome for a project whose named files share one block."""
    workspace = tmp_path / "ws"
    _write(workspace, "openfactory.yaml", _MANIFEST)
    for index, name in enumerate(names):
        _write(workspace, f"src/shop/{name}", f"head{index}\n{_block(40)}\ntail{index}\n")
    gate = QualityGate(_settings(tmp_path), sandbox=sandbox or _ScanningSandbox())
    return await gate.run(workspace, run_id="run_x", emit=_emit)


async def test_a_test_may_repeat_the_source(tmp_path: Path) -> None:
    outcome = await _judge(tmp_path, ["cart.js", "cart.test.js"])

    assert outcome.passed, outcome.full_report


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


async def test_files_of_one_name_are_told_apart_by_their_full_paths(tmp_path: Path) -> None:
    outcome = await _judge(tmp_path, ["cart/index.js", "order/index.js"])

    places = {"src/shop/cart/index.js", "src/shop/order/index.js"}
    assert {finding.file for finding in outcome.findings} == places
    for report in (outcome.report, outcome.full_report):
        named = re.findall(r"\S*index\.js", report)
        assert set(named) == places


@pytest.mark.parametrize("file", ["index.js", "/workspace/src/shop/index.js", "./src/shop/index.js"])
async def test_a_finding_without_the_full_path_is_refused(tmp_path: Path, file: str) -> None:
    workspace = tmp_path / "ws"
    _write(workspace, "src/shop/index.js", "VALUE\n")
    answer = json.dumps({"findings": [asdict(_finding(file, 0))]})

    outcome = await QualityGate(
        _settings(tmp_path), sandbox=_Sandbox(SandboxResult(0, answer, "", []))
    ).run(workspace, run_id="run_x", emit=_emit)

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
