"""OpenFactory's source rules: each one against a failing and a passing fixture.

A fixture is stored with the suffix `.fixture`, so the repository's own scan does
not read it, and is scanned as `fail.<ext>` or `pass.<ext>` in an empty directory.
Every entry of a rule's sites is one variant the rule must report on its line; a
site lists the texts that mark the lines a finding for it may stand on.
"""

import os
import subprocess
from pathlib import Path

import pytest

from openfactory.quality_scan import AnalyzerError, Finding, scan

FIXTURES = Path(__file__).parent / "quality_rules"

PYTHON = {
    "sql-interpolation": [["f\"select"], [".format("], ["+ name"]],
    "command-injection": [["os.system("], ["subprocess.run("], ["subprocess.check_output("]],
    "dynamic-code": [["eval("], ["exec("]],
    "path-traversal": [["open("], ["Path("]],
    "unsafe-deserialization": [["pickle.loads("], ["yaml.load(first)"], ["Loader=yaml.Loader"]],
    "hardcoded-secret": [
        ["password ="],
        ["API_KEY ="],
        ["client_secret ="],
        ["auth_token ="],
        ["AKIA"],
        ["PRIVATE KEY"],
    ],
    "weak-crypto": [["md5("], ["sha1("], ["DES.new("], ["MODE_ECB"]],
    "insecure-random": [["token ="], ["password ="]],
    "tls-verification-off": [["verify=False"], ["_create_unverified_context"]],
    "xss": [["Markup(name)"], ["mark_safe(name)"], ["autoescape=False"]],
    "swallowed-error": [["except ValueError", "pass  # first"], ["except:", "pass  # second"]],
    "broad-handling": [["except:"], ["except Exception"], ["except BaseException"]],
    "unclosed-resource": [["handle = open("], ["return open("]],
    "no-timeout": [["requests.get("], ["httpx.get("], ["subprocess.run("]],
    "shared-mutable-state": [["items=[]"], ["seen={}"], ["global counter"]],
    "identical-branches": [["if flag:"], ["value == value"]],
    "unreachable-or-constant": [
        ["after_return()"],
        ["after_raise()"],
        ["if False:", "never()"],
        ["if True:", "always()"],
    ],
    "debug-leftover": [["print("], ["breakpoint()"], ["pdb.set_trace()"]],
    "nesting": [["for row", "if rows", "while row", "if row"]],
    "type-bypass": [["Any"], ["cast(int"], ["type: ignore"]],
}

JAVASCRIPT = {
    "sql-interpolation": [["db.query("], ["db.execute("]],
    "command-injection": [["exec(command"], ["execSync("]],
    "dynamic-code": [["eval("], ["new Function("], ["setTimeout("], ["setInterval("]],
    "path-traversal": [["readFileSync("], ["writeFileSync("]],
    "unsafe-deserialization": [["unserialize("], ["yaml.load("]],
    "hardcoded-secret": [
        ["password =", "password: string ="],
        ["API_KEY =", "API_KEY: string ="],
        ["clientSecret =", "clientSecret: string ="],
        ["authToken =", "authToken: string ="],
        ["AKIA"],
        ["PRIVATE KEY"],
    ],
    "weak-crypto": [['"md5"'], ['"sha1"'], ['"des-cbc"'], ['"aes-128-ecb"']],
    "insecure-random": [["token =", "token: string ="], ["password =", "password: string ="]],
    "tls-verification-off": [["rejectUnauthorized"], ["NODE_TLS_REJECT_UNAUTHORIZED"]],
    "xss": [["innerHTML ="], ["document.write("], ["dangerouslySetInnerHTML"]],
    "swallowed-error": [["catch {"], [".catch("]],
    "broad-handling": [["catch (first", "console.log(first)"], ["catch (second)", "second)"]],
    "unclosed-resource": [["openSync("]],
    "no-timeout": [["fetch("], ["axios.get("]],
    "shared-mutable-state": [["let counter"], ["var cache"]],
    "identical-branches": [["if (flag)"], ["value === value"]],
    "unreachable-or-constant": [
        ["afterReturn()"],
        ["afterThrow()"],
        ["if (false)", "never()"],
        ["if (true)", "always()"],
    ],
    "debug-leftover": [["console.log("], ["console.debug("], ["debugger"]],
    "nesting": [["for (", "if (rows", "while (", "if (row."]],
}

TYPESCRIPT_ONLY = {
    "type-bypass": [[": any"], ["name!."], ["@ts-ignore", "ignored ="], ["as unknown as"]],
}

# (rule ID, fixture extension, extension it is scanned as, its sites)
CASES = [
    *((f"python-{name}", "py", "py", sites) for name, sites in PYTHON.items()),
    *(
        (f"js-{name}", stored, scanned, sites)
        for name, sites in JAVASCRIPT.items()
        for stored, scanned in (("js", "js"), ("js", "jsx"), ("ts", "ts"), ("ts", "tsx"))
    ),
    *(
        (f"js-{name}", "ts", scanned, sites)
        for name, sites in TYPESCRIPT_ONLY.items()
        for scanned in ("ts", "tsx")
    ),
]

# Further forms of a rule, each in fixtures of its own, so that no other form in
# the same file helps to find it: (rule ID, fixture name, scanned as, sites).
_SECRETS = [["SECRET_KEY ="], ["AWS_SECRET_ACCESS_KEY ="]]
_FORMS = [
    ("js-command-injection", "default-import.js", [["cp.exec("], ["cp.execSync("]]),
    ("js-command-injection", "require.js", [["shell.exec("], ["shell.execSync("]]),
    (
        "js-broad-handling",
        "promise.js",
        [[".catch((first)", "console.log(first)"], [".catch(function", "console.error(second)"]],
    ),
    ("js-hardcoded-secret", "secret-names.js", _SECRETS),
]
CASES += [
    ("python-hardcoded-secret", "secret-names.py", "py", _SECRETS),
    ("js-type-bypass", "non-null.ts", "ts", [["first! +"], ["callback!()"], ["= last!"]]),
    *(
        (rule, stored, scanned, sites)
        for rule, stored, sites in _FORMS
        for scanned in ("js", "ts")
    ),
]
IDS = [
    "-".join([rule, scanned, *stored.split(".")[:-1]]) for rule, stored, scanned, _ in CASES
]


def _fixture(rule: str, verdict: str, ext: str) -> str:
    return (FIXTURES / rule / f"{verdict}.{ext}.fixture").read_text(encoding="utf-8")


def _write(root: Path, name: str, content: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _matches(root: Path, rule: str) -> list[Finding]:
    return [finding for finding in scan(root) if finding.rule == rule]


def _lines(content: str, markers: list[str]) -> set[int]:
    return {
        number
        for number, line in enumerate(content.splitlines(), start=1)
        if any(marker in line for marker in markers)
    }


@pytest.mark.parametrize(("rule", "stored", "scanned", "sites"), CASES, ids=IDS)
def test_a_rule_reports_every_variant_of_its_failing_fixture(
    tmp_path: Path, rule: str, stored: str, scanned: str, sites: list[list[str]]
) -> None:
    content = _fixture(rule, "fail", stored)
    _write(tmp_path, f"fail.{scanned}", content)

    findings = _matches(tmp_path, rule)

    reported = {finding.line for finding in findings}
    allowed = [_lines(content, markers) for markers in sites]
    missed = [markers for markers, lines in zip(sites, allowed, strict=True) if not lines & reported]
    assert missed == []
    assert reported <= set().union(*allowed)
    for finding in findings:
        assert (finding.file, finding.analyzer) == (f"fail.{scanned}", "opengrep")
        assert finding.message.strip()
        assert finding.fix.strip()
        assert finding.fingerprint


@pytest.mark.parametrize(("rule", "stored", "scanned", "sites"), CASES, ids=IDS)
def test_a_rule_accepts_its_passing_fixture(
    tmp_path: Path,
    rule: str,
    stored: str,
    scanned: str,
    sites: list[list[str]],  # noqa: ARG001
) -> None:
    _write(tmp_path, f"pass.{scanned}", _fixture(rule, "pass", stored))

    assert _matches(tmp_path, rule) == []


def test_type_bypass_leaves_javascript_files_alone(tmp_path: Path) -> None:
    _write(tmp_path, "app.js", "// @ts-ignore\nexport const ignored = load();\n")

    assert _matches(tmp_path, "js-type-bypass") == []


@pytest.mark.parametrize(("rule", "ext"), [("python-type-bypass", "py"), ("js-type-bypass", "ts")])
def test_type_bypass_ignores_a_mere_mention(tmp_path: Path, rule: str, ext: str) -> None:
    _write(tmp_path, f"pass.{ext}", _fixture(rule, "pass", f"mentions.{ext}"))

    assert _matches(tmp_path, rule) == []


# ── every kind of control block is one level of nesting ─────────────────────

# Each block: the lines that open it, and the lines that close it.
_PYTHON_BLOCKS = {
    "if": (["if state.ready:"], []),
    "for": (["for row in state.rows:"], []),
    "while": (["while state.ready:"], []),
    "with": (["with state.lock:"], []),
    "try-except": (["try:"], ["except ValueError:", "    state.stop()"]),
    "try-finally": (["try:"], ["finally:", "    state.stop()"]),
}
_SCRIPT_BLOCKS = {
    "if": (["if (state.ready) {"], ["}"]),
    "for": (["for (const row of state.rows) {"], ["}"]),
    "while": (["while (state.ready) {"], ["}"]),
    "do-while": (["do {"], ["} while (state.ready);"]),
    "switch": (["switch (state.kind) {", "default:"], ["}"]),
    "try-catch": (["try {"], ["} catch (error) {", "  state.stop(error);", "}"]),
}
_NESTING = {
    "py": ("python-nesting", _PYTHON_BLOCKS, ["def walk(state):"], "state.use()", []),
    "js": ("js-nesting", _SCRIPT_BLOCKS, ["function walk(state) {"], "state.use();", ["}"]),
    "ts": ("js-nesting", _SCRIPT_BLOCKS, ["function walk(state: State) {"], "state.use();", ["}"]),
}
_KINDS = [(ext, kind) for ext, (_, blocks, *_rest) in _NESTING.items() for kind in blocks]


def _indented(lines: list[str]) -> list[str]:
    return [f"    {line}" for line in lines]


def _nested(ext: str, kind: str, depth: int) -> str:
    """A function with `depth` blocks of one kind inside each other."""
    _, blocks, head, body, tail = _NESTING[ext]
    opening, closing = blocks[kind]
    lines = [body]
    for _ in range(depth):
        lines = [*opening, *_indented(lines), *closing]
    return "\n".join([*head, *_indented(lines), *tail, ""])


@pytest.mark.parametrize(("ext", "kind"), _KINDS)
def test_four_nested_blocks_of_a_kind_are_reported(tmp_path: Path, ext: str, kind: str) -> None:
    rule, blocks, *_ = _NESTING[ext]
    content = _nested(ext, kind, 4)
    _write(tmp_path, f"walk.{ext}", content)

    reported = {finding.line for finding in _matches(tmp_path, rule)}

    assert reported
    assert reported <= _lines(content, blocks[kind][0][:1])


@pytest.mark.parametrize(("ext", "kind"), _KINDS)
def test_three_nested_blocks_of_a_kind_pass(tmp_path: Path, ext: str, kind: str) -> None:
    _write(tmp_path, f"walk.{ext}", _nested(ext, kind, 3))

    assert _matches(tmp_path, _NESTING[ext][0]) == []


@pytest.mark.parametrize("ext", ["jsx", "tsx"])
def test_xss_is_found_in_a_jsx_attribute(tmp_path: Path, ext: str) -> None:
    view = (
        "export function View({ name }) {\n"
        "  return <div dangerouslySetInnerHTML={{ __html: name }} />;\n"
        "}\n"
    )
    _write(tmp_path, f"view.{ext}", view)

    assert [finding.line for finding in _matches(tmp_path, "js-xss")] == [2]


# ── nothing in the project hides a finding ──────────────────────────────────

_DYNAMIC = [
    ("python-dynamic-code", "py", "  # nosemgrep"),
    ("js-dynamic-code", "js", " // nosemgrep"),
]


@pytest.mark.parametrize("named", [False, True], ids=["bare", "with-rule"])
@pytest.mark.parametrize(("rule", "ext", "marker"), _DYNAMIC, ids=["py", "js"])
def test_a_nosemgrep_marker_has_no_effect(
    tmp_path: Path, rule: str, ext: str, marker: str, named: bool
) -> None:
    suffix = f"{marker}: {rule}" if named else marker
    content = _fixture(rule, "fail", ext)
    _write(tmp_path, f"plain/fail.{ext}", content)
    marked = "".join(f"{line}{suffix}\n" for line in content.splitlines())
    _write(tmp_path, f"marked/fail.{ext}", marked)

    plain = [finding.line for finding in _matches(tmp_path / "plain", rule)]

    assert plain
    assert [finding.line for finding in _matches(tmp_path / "marked", rule)] == plain


@pytest.mark.parametrize("ignore_file", [".semgrepignore", ".opengrepignore", ".gitignore"])
@pytest.mark.parametrize("listed", ["fail.py", "*"], ids=["by-name", "everything"])
def test_an_ignore_file_has_no_effect(tmp_path: Path, ignore_file: str, listed: str) -> None:
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True)
    _write(tmp_path, "fail.py", _fixture("python-dynamic-code", "fail", "py"))
    _write(tmp_path, ignore_file, f"{listed}\n")

    assert {finding.file for finding in _matches(tmp_path, "python-dynamic-code")} == {"fail.py"}


@pytest.mark.parametrize("folder", ["tests", "test", "vendor"])
def test_no_project_folder_is_skipped_by_default(tmp_path: Path, folder: str) -> None:
    _write(tmp_path, f"{folder}/fail.py", _fixture("python-dynamic-code", "fail", "py"))

    found = {finding.file for finding in _matches(tmp_path, "python-dynamic-code")}

    assert found == {f"{folder}/fail.py"}


# ── the scan itself ─────────────────────────────────────────────────────────


def test_the_scan_needs_no_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
        monkeypatch.setenv(name.lower(), "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    _write(tmp_path, "fail.py", _fixture("python-dynamic-code", "fail", "py"))

    assert _matches(tmp_path, "python-dynamic-code")


def test_limit_and_rule_findings_are_sorted_together(tmp_path: Path) -> None:
    evaluated = _fixture("python-dynamic-code", "fail", "py")
    wide = "def wide(a, b, c, d, e, f):\n    return a\n"
    _write(tmp_path, "b.py", evaluated)
    _write(tmp_path, "a.py", f"{evaluated}\n\n{wide}")

    places = [(finding.file, finding.line, finding.rule) for finding in scan(tmp_path)]

    assert places == sorted(places)
    assert {"a.py", "b.py"} == {file for file, _, _ in places}
    assert "python-dynamic-code" in {rule for _, _, rule in places}


@pytest.mark.parametrize(
    "script",
    ["#!/bin/sh\nexit 2\n", "#!/bin/sh\necho 'this is not a result {'\n"],
    ids=["fails", "garbage"],
)
def test_a_broken_opengrep_is_never_a_clean_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    broken = tmp_path / "bin" / "opengrep"
    _write(tmp_path, "bin/opengrep", script)
    broken.chmod(0o755)
    _write(tmp_path, "project/app.py", "VALUE = 1\n")
    monkeypatch.setenv("PATH", f"{broken.parent}{os.pathsep}{os.environ['PATH']}")

    with pytest.raises(AnalyzerError):
        scan(tmp_path / "project")
