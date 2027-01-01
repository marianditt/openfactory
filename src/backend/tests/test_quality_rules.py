"""OpenFactory's source rules: what each one reports, and what it leaves alone.

The samples are in `quality_rules/<rule>/`: `fail.<ext>.fixture` contains every
variant that the rule must report, `pass.<ext>.fixture` the accepted ways. The
suffix `.fixture` keeps them out of the repository's own scan.

To add a variant, add it to the `fail` file and its text to the table below. To add
a rule, add both files and a line to the table. `rule_samples.py` does the rest.
"""

import os
import subprocess
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from analyzer_scans import findings_in, write_files
from rule_samples import Sample, samples_of, scan_together, stored

from openfactory.quality_scan import AnalyzerError, Finding, scan

# A site is one variant that the rule must report: a text on the line where the
# finding stands. With several texts, any of their lines is right.
Site = list[str]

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

_JAVASCRIPT_FILES = (("js", "js"), ("js", "jsx"), ("ts", "ts"), ("ts", "tsx"))
_TYPESCRIPT_FILES = (("ts", "ts"), ("ts", "tsx"))

# (rule, name of its samples, extension they are scanned with, sites)
RULES = [
    *((f"python-{rule}", "py", "py", sites) for rule, sites in PYTHON.items()),
    *(
        (f"js-{rule}", name, extension, sites)
        for rule, sites in JAVASCRIPT.items()
        for name, extension in _JAVASCRIPT_FILES
    ),
    *(
        (f"js-{rule}", name, extension, sites)
        for rule, sites in TYPESCRIPT_ONLY.items()
        for name, extension in _TYPESCRIPT_FILES
    ),
]

# Further forms of a rule, each in fixtures of its own, so that no other form in
# the same file helps to find it: (rule, name of its samples, sites).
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
RULES += [
    ("python-hardcoded-secret", "secret-names.py", "py", _SECRETS),
    ("js-type-bypass", "non-null.ts", "ts", [["first! +"], ["callback!()"], ["= last!"]]),
    *(
        (rule, name, extension, sites)
        for rule, name, sites in _FORMS
        for extension in ("js", "ts")
    ),
]


def _id(rule: str, name: str, extension: str) -> str:
    form = name.split(".")[:-1]
    return "-".join([rule, extension, *form])


# ── the findings ────────────────────────────────────────────────────────────


@pytest.fixture(scope="session")
def findings_of(request: pytest.FixtureRequest) -> Callable[[Sample], list[Finding]]:
    """What the scan reports about a sample, by all rules."""
    return scan_together(samples_of(request.session.items)).__getitem__


def _assert_reported(sample: Sample, sites: list[Site], findings: list[Finding]) -> None:
    """The rule reports every site, nothing else, and says what to do."""
    own = [finding for finding in findings if finding.rule == sample.rule]
    reported = {finding.line for finding in own}
    missed = [site for site in sites if not sample.lines_with(*site) & reported]
    assert missed == [], "variants that the rule does not report"
    expected = sample.lines_with(*(text for site in sites for text in site))
    assert reported <= expected, "the rule reports lines that are no offence"
    for finding in own:
        assert finding.analyzer == "opengrep"
        assert finding.message.strip()
        assert finding.fix.strip()
        assert finding.fingerprint


# "No finding" alone would also be true for a file that was never read. So each
# clean sample ends with an offence against another rule, which must be found.
_LAST_LINES = {
    "py": {"python-dynamic-code": "eval(last_line)", "python-debug-leftover": "breakpoint()"},
    "js": {"js-dynamic-code": "eval(lastLine);", "js-debug-leftover": "debugger;"},
}


def _clean(rule: str, extension: str, content: str) -> tuple[Sample, str]:
    """A clean sample, and the other rule that its last line offends."""
    offences = _LAST_LINES["py" if extension == "py" else "js"]
    other, offence = next(item for item in offences.items() if item[0] != rule)
    return Sample(rule, f"pass.{extension}", f"{content}\n{offence}\n"), other


def _assert_accepted(sample: Sample, other_rule: str, findings: list[Finding]) -> None:
    """The rule reports nothing, although the scan read the file to its end."""
    last_line = len(sample.content.splitlines())
    assert (other_rule, last_line) in {(f.rule, f.line) for f in findings}, "never scanned"
    assert [f.line for f in findings if f.rule == sample.rule] == []


# ── every rule ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("sample", "sites"),
    [
        pytest.param(
            Sample(rule, f"fail.{extension}", stored(rule, f"fail.{name}")),
            sites,
            id=_id(rule, name, extension),
        )
        for rule, name, extension, sites in RULES
    ],
)
def test_a_rule_reports_every_variant(sample: Sample, sites: list[Site], findings_of) -> None:
    _assert_reported(sample, sites, findings_of(sample))


_ACCEPTED = [
    *(
        pytest.param(
            *_clean(rule, extension, stored(rule, f"pass.{name}")), id=_id(rule, name, extension)
        )
        for rule, name, extension, _ in RULES
    ),
    pytest.param(
        *_clean("python-type-bypass", "py", stored("python-type-bypass", "pass.mentions.py")),
        id="python-type-bypass-mere-mention",
    ),
    pytest.param(
        *_clean("js-type-bypass", "ts", stored("js-type-bypass", "pass.mentions.ts")),
        id="js-type-bypass-mere-mention",
    ),
    pytest.param(
        *_clean("js-type-bypass", "js", "// @ts-ignore\nexport const ignored = load();\n"),
        id="js-type-bypass-in-javascript",
    ),
]


@pytest.mark.parametrize(("sample", "other_rule"), _ACCEPTED)
def test_a_rule_accepts_clean_code(sample: Sample, other_rule: str, findings_of) -> None:
    _assert_accepted(sample, other_rule, findings_of(sample))


_VIEW = """export function View({ name }) {
  return <div dangerouslySetInnerHTML={{ __html: name }} />;
}
"""


@pytest.mark.parametrize(
    "sample",
    [Sample("js-xss", "view.jsx", _VIEW), Sample("js-xss", "view.tsx", _VIEW)],
    ids=["jsx", "tsx"],
)
def test_xss_is_found_in_a_jsx_attribute(sample: Sample, findings_of) -> None:
    _assert_reported(sample, [["dangerouslySetInnerHTML"]], findings_of(sample))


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

def _indented(lines: list[str]) -> list[str]:
    return [f"    {line}" for line in lines]


def _nested(extension: str, kind: str, depth: int) -> str:
    """A function with `depth` blocks of one kind inside each other."""
    _, blocks, head, body, tail = _NESTING[extension]
    opening, closing = blocks[kind]
    lines = [body]
    for _ in range(depth):
        lines = [*opening, *_indented(lines), *closing]
    return "\n".join([*head, *_indented(lines), *tail, ""])


# (rule, extension, kind of block, the line that opens it)
_BLOCKS = [
    (rule, extension, kind, opening[0])
    for extension, (rule, blocks, *_) in _NESTING.items()
    for kind, (opening, _) in blocks.items()
]


@pytest.mark.parametrize(
    ("sample", "opening"),
    [
        pytest.param(
            Sample(rule, f"walk.{extension}", _nested(extension, kind, 4)),
            opening,
            id=f"{extension}-{kind}",
        )
        for rule, extension, kind, opening in _BLOCKS
    ],
)
def test_four_nested_blocks_of_a_kind_are_reported(
    sample: Sample, opening: str, findings_of
) -> None:
    _assert_reported(sample, [[opening]], findings_of(sample))


@pytest.mark.parametrize(
    ("sample", "other_rule"),
    [
        pytest.param(
            *_clean(rule, extension, _nested(extension, kind, 3)), id=f"{extension}-{kind}"
        )
        for rule, extension, kind, _ in _BLOCKS
    ],
)
def test_three_nested_blocks_of_a_kind_pass(
    sample: Sample, other_rule: str, findings_of
) -> None:
    _assert_accepted(sample, other_rule, findings_of(sample))


# ── nothing in the project hides a finding ──────────────────────────────────

_EVAL = {"fail.py": stored("python-dynamic-code", "fail.py")}


def _files_with_eval(files: dict[str, str]) -> set[str]:
    return {f.file for f in findings_in(files) if f.rule == "python-dynamic-code"}


def _with_marker(sample: Sample, marker: str) -> Sample:
    """The sample with a comment on each line that switches Semgrep off."""
    marked = "".join(f"{line}  {marker}\n" for line in sample.content.splitlines())
    return replace(sample, content=marked)


_PYTHON_EVAL = Sample("python-dynamic-code", "fail.py", _EVAL["fail.py"])
_SCRIPT_EVAL = Sample("js-dynamic-code", "fail.js", stored("js-dynamic-code", "fail.js"))


@pytest.mark.parametrize(
    ("plain", "marked"),
    [
        (_PYTHON_EVAL, _with_marker(_PYTHON_EVAL, "# nosemgrep")),
        (_PYTHON_EVAL, _with_marker(_PYTHON_EVAL, "# nosemgrep: python-dynamic-code")),
        (_SCRIPT_EVAL, _with_marker(_SCRIPT_EVAL, "// nosemgrep")),
        (_SCRIPT_EVAL, _with_marker(_SCRIPT_EVAL, "// nosemgrep: js-dynamic-code")),
    ],
    ids=["py-bare", "py-with-rule", "js-bare", "js-with-rule"],
)
def test_a_nosemgrep_marker_has_no_effect(plain: Sample, marked: Sample, findings_of) -> None:
    expected = [f.line for f in findings_of(plain) if f.rule == plain.rule]

    assert expected
    assert [f.line for f in findings_of(marked) if f.rule == marked.rule] == expected


@pytest.mark.parametrize("ignore_file", [".semgrepignore", ".opengrepignore", ".gitignore"])
@pytest.mark.parametrize("listed", ["fail.py", "*"], ids=["by-name", "everything"])
def test_an_ignore_file_has_no_effect(tmp_path: Path, ignore_file: str, listed: str) -> None:
    subprocess.run(["git", "init", "--quiet"], cwd=tmp_path, check=True, timeout=30)
    write_files(tmp_path, {**_EVAL, ignore_file: f"{listed}\n"})

    assert "python-dynamic-code" in {finding.rule for finding in scan(tmp_path)}


def test_no_project_folder_is_skipped_by_default() -> None:
    files = {f"{folder}/fail.py": _EVAL["fail.py"] for folder in ("tests", "test", "vendor")}

    assert _files_with_eval(files) == set(files)


# ── the scan itself ─────────────────────────────────────────────────────────


def test_the_scan_needs_no_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    unreachable = "http://127.0.0.1:9"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, unreachable)
        monkeypatch.setenv(name.lower(), unreachable)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    findings = scan(write_files(tmp_path, _EVAL))

    assert "python-dynamic-code" in {finding.rule for finding in findings}


def test_limit_and_rule_findings_are_sorted_together() -> None:
    wide = "def wide(a, b, c, d, e, f):\n    return a\n"

    findings = findings_in({"b.py": _EVAL["fail.py"], "a.py": f"{_EVAL['fail.py']}\n\n{wide}"})

    places = [(finding.file, finding.line, finding.rule) for finding in findings]
    assert places == sorted(places)
    assert {"a.py", "b.py"} == {file for file, _, _ in places}
    assert {"parameters", "python-dynamic-code"} <= {rule for _, _, rule in places}


_HALF_READ = '{"results": [], "errors": [{"level": "warn", "message": "app.py: syntax error"}]}'


@pytest.mark.parametrize(
    "script",
    [
        "#!/bin/sh\nexit 2\n",
        "#!/bin/sh\necho 'this is not a result {'\n",
        f"#!/bin/sh\necho '{_HALF_READ}'\n",
    ],
    ids=["fails", "garbage", "file-read-in-part"],
)
def test_a_broken_opengrep_is_never_a_clean_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    write_files(tmp_path, {"bin/opengrep": script, "project/app.py": "VALUE = 1\n"})
    (tmp_path / "bin" / "opengrep").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")

    with pytest.raises(AnalyzerError):
        scan(tmp_path / "project")
