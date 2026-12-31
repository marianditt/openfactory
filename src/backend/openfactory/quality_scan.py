"""Run the quality analyzers over a directory and normalize their findings.

This module is the whole program of the `openfactory-quality` image, so it uses
the standard library alone. The limits and the analyzer configuration are the
factory's: nothing in the scanned tree changes them.
"""

from __future__ import annotations

import csv
import functools
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

MAX_COMPLEXITY = 10
MAX_LENGTH = 50
MAX_PARAMETERS = 5
# A duplicated block of this many lexical tokens is a finding.
DUPLICATE_TOKENS = 50
# What a breach of each limit says.
_LIMIT_MESSAGES = {
    "complexity": "Complexity is {measured}, the limit is {limit}.",
    "function-length": "Function length is {measured} lines, the limit is {limit}.",
    "parameters": "The function has {measured} parameters, the limit is {limit}.",
    "duplication": "The block has {measured} tokens, the limit is {limit}.",
}

_SKIPPED_DIRS = frozenset({".git", ".openfactory"})
# Comments that switch an analyzer off, and what the scanned copy carries instead.
_MARKERS = (
    (re.compile(rb"jscpd:ignore"), rb"jscpd_ignore"),
    (re.compile(rb"lizard(\s+)forgiv"), rb"lizard_\1forgiv"),
    (re.compile(rb"GENERATED CODE"), rb"GENERATED_CODE"),
    (re.compile(rb"nosem"), rb"no_sem"),
    (re.compile(rb"noopengrep"), rb"no_opengrep"),
)
# Files through which a project would hide other files from an analyzer.
_IGNORE_FILES = frozenset({".gitignore", ".semgrepignore", ".opengrepignore"})
# The languages OpenFactory knows. Lizard reads any other file it is handed as C.
_LIZARD_SUFFIXES = frozenset(
    {".py", ".go", ".js", ".cjs", ".mjs", ".jsx", ".ts", ".tsx"}
)
_LIZARD_BATCH = 200
# The languages that have source rules.
_RULED_SUFFIXES = _LIZARD_SUFFIXES - {".go"}
_OPENGREP_BATCH = 200
# No marker or ignore file of the project, and no file left out for its size or
# the time it takes.
_OPENGREP_OPTIONS = (
    "--json",
    "--disable-nosem",
    "--no-git-ignore",
    "--max-target-bytes=0",
    "--timeout=0",
)
# No metrics and no version check. As variables, because Opengrep refuses an
# option it does not know.
_OFFLINE = {"SEMGREP_SEND_METRICS": "off", "SEMGREP_ENABLE_VERSION_CHECK": "0"}
_LIZARD_COLUMNS = 11
_SNIPPET_LINES = 20
_SNIPPET_LINE_LENGTH = 200
_TIMEOUT = 1800
_LISTED_ENTRIES = 10
# What jscpd prints once its detection has run to the end.
_DETECTION_FINISHED = "Detection time"
_HASH_COMMENTS = frozenset({"python", "bash", "yaml", "toml", "makefile"})
_STRING = r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`'
_TOKEN = re.compile(
    _STRING + r"|\w+"
    r"|===|!==|\*\*=|//=|<<=|>>=|\.\.\.|->|=>|::|==|!=|<=|>=|&&|\|\||\+\+|--|\+=|-=|\*=|/="
    r"|<<|>>|\*\*|:=|\?\.|\?\?|[^\s\w]"
)


class AnalyzerError(RuntimeError):
    """An analyzer did not run, or its output cannot be read."""


@dataclass(frozen=True, kw_only=True)
class Finding:
    """One thing that is wrong, in one place."""

    analyzer: str
    rule: str
    file: str
    line: int
    code: str
    message: str
    fix: str
    # Identifies the whole flagged code, wherever its lines stand.
    fingerprint: str = ""


def limit_message(rule: str, measured: int, limit: int) -> str:
    """The sentence for a breach of a limit."""
    # A stored result may name any rule, and it has to stay readable.
    template = _LIMIT_MESSAGES.get(rule, "{rule} is {measured}, the limit is {limit}.")
    return template.format(rule=rule, measured=measured, limit=limit)


def scan(root: Path) -> list[Finding]:
    """Every finding in `root`, which is read and never written; [] when clean."""
    root = Path(root).resolve()
    with tempfile.TemporaryDirectory(prefix="openfactory-quality-") as temporary:
        work = Path(temporary).resolve()
        copy = work / "tree"
        files = _copy_tree(root, copy)
        if not files:
            return []
        findings = [
            *_lizard(root, copy, work, files),
            *_jscpd(root, copy, work),
            *_opengrep(root, copy, files),
        ]
    return sorted(set(findings), key=lambda item: (item.file, item.line, item.rule))


def _source_files(root: Path) -> Iterator[str]:
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(entry for entry in dirs if entry not in _SKIPPED_DIRS)
        for name in sorted(names):
            path = Path(base, name)
            if name not in _IGNORE_FILES and path.is_file() and not path.is_symlink():
                yield path.relative_to(root).as_posix()


def _copy_tree(root: Path, copy: Path) -> list[str]:
    """Copy the files to scan, without the markers that silence an analyzer."""
    copy.mkdir()
    files = list(_source_files(root))
    for rel in files:
        content = (root / rel).read_bytes()
        for marker, replacement in _MARKERS:
            content = marker.sub(replacement, content)
        (copy / rel).parent.mkdir(parents=True, exist_ok=True)
        (copy / rel).write_bytes(content)
    return files


def _console(done: subprocess.CompletedProcess[str]) -> str:
    """What an analyzer call ended with, for an error message."""
    return (
        f"exit code {done.returncode}\n"
        f"stdout: {done.stdout.strip() or '(empty)'}\n"
        f"stderr: {done.stderr.strip() or '(empty)'}"
    )


def _listing(directory: Path) -> str:
    """The first entries of a directory with their sizes, for an error message."""
    try:
        entries = sorted(directory.iterdir())
        listed = [
            f"{entry.name[:80]} ({entry.lstat().st_size} bytes)"
            for entry in entries[:_LISTED_ENTRIES]
        ]
    except OSError as exc:
        return f"cannot be listed: {exc}"
    if len(entries) > len(listed):
        listed.append(f"and {len(entries) - len(listed)} more")
    return ", ".join(listed) or "(empty)"


def _json_errors(stdout: str) -> str:
    """The `errors` of a JSON report, as a part of an error message; "" without one.

    Opengrep writes a summary to stderr, and names the failing rule only here.
    """
    try:
        errors = json.loads(stdout)["errors"]
    except (ValueError, KeyError, TypeError):
        return ""
    return f"\nerrors: {json.dumps(errors)}"


def _run(program: str, arguments: list[str], work: Path) -> subprocess.CompletedProcess[str]:
    """One analyzer call, from a directory that holds no project configuration."""
    binary = shutil.which(program)
    if binary is None:
        raise AnalyzerError(f"{program} is not installed")
    try:
        done = subprocess.run(
            [binary, *arguments],
            cwd=work,
            env={**os.environ, **_OFFLINE},
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnalyzerError(f"{program} could not run: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() + _json_errors(done.stdout)
        raise AnalyzerError(f"{program} failed with exit code {done.returncode}: {detail}")
    return done


def _flagged_lines(path: Path, start: int, end: int) -> list[str]:
    return path.read_text(encoding="utf-8", errors="replace").split("\n")[start - 1 : end]


def _snippet(path: Path, start: int, end: int) -> str:
    chosen = _flagged_lines(path, start, end)[:_SNIPPET_LINES]
    return "\n".join(line[:_SNIPPET_LINE_LENGTH] for line in chosen)


def _fingerprint(path: Path, start: int, end: int) -> str:
    """A digest of all the flagged code, not only of what the snippet shows."""
    code = "\n".join(line.rstrip("\r") for line in _flagged_lines(path, start, end))
    return hashlib.sha256(code.strip("\n").encode()).hexdigest()


# ── Lizard ───────────────────────────────────────────────────────────────────


def _batches(copy: Path, files: list[str]) -> Iterator[list[str]]:
    """The files in groups without two of equal content.

    Lizard reads only the first of identical files within one call.
    """
    groups: list[list[str]] = []
    seen: dict[bytes, int] = {}
    for rel in files:
        if Path(rel).suffix.lower() not in _LIZARD_SUFFIXES:
            continue
        digest = hashlib.sha256((copy / rel).read_bytes()).digest()
        index = seen.get(digest, 0)
        seen[digest] = index + 1
        if index == len(groups):
            groups.append([])
        groups[index].append(str(copy / rel))
    for group in groups:
        for start in range(0, len(group), _LIZARD_BATCH):
            yield group[start : start + _LIZARD_BATCH]


def _lizard(root: Path, copy: Path, work: Path, files: list[str]) -> Iterator[Finding]:
    for batch in _batches(copy, files):
        output = _run("lizard", ["--csv", "--ignore_warnings", "-1", *batch], work)
        for row in csv.reader(io.StringIO(output.stdout)):
            yield from _function_findings(root, copy, row)


def _function_findings(root: Path, copy: Path, row: list[str]) -> Iterator[Finding]:
    if len(row) != _LIZARD_COLUMNS:
        raise AnalyzerError(f"unreadable lizard output: {','.join(row)[:500]}")
    try:
        length, complexity, parameters = int(row[0]), int(row[1]), int(row[3])
        start, end = int(row[9]), int(row[10])
        rel = Path(row[6]).relative_to(copy).as_posix()
    except ValueError as exc:
        raise AnalyzerError(f"unreadable lizard output: {exc}") from exc
    limits = (
        ("complexity", complexity, MAX_COMPLEXITY,
         "Reduce the branches: return early, or move decisions into smaller functions."),
        ("function-length", length, MAX_LENGTH,
         "Split the function into smaller functions, each with one purpose."),
        ("parameters", parameters, MAX_PARAMETERS,
         "Pass fewer parameters: group related values into one object."),
    )
    for rule, measured, required, fix in limits:
        if measured > required:
            yield Finding(
                analyzer="lizard",
                rule=rule,
                file=rel,
                line=start,
                code=_snippet(root / rel, start, end),
                message=limit_message(rule, measured, required),
                fix=fix,
                fingerprint=_fingerprint(root / rel, start, end),
            )


# ── jscpd ────────────────────────────────────────────────────────────────────


def _jscpd(root: Path, copy: Path, work: Path) -> Iterator[Finding]:
    report = work / "report"
    config = work / "jscpd.json"
    config.write_text(
        json.dumps(
            {
                "minTokens": DUPLICATE_TOKENS,
                # The token count alone decides: no line or size threshold.
                "minLines": 0,
                "maxLines": 100_000_000,
                "maxSize": "1gb",
                # Comments, blanks, and newlines are not tokens.
                "mode": "weak",
                "reporters": ["json"],
                "output": str(report),
                "absolute": True,
                "gitignore": False,
                "ignore": [],
                # What jscpd prints is quoted when it leaves no report.
                "silent": False,
            }
        ),
        encoding="utf-8",
    )
    report.mkdir()
    done = _run("jscpd", ["--config", str(config), str(copy)], work)
    try:
        written = report / "jscpd-report.json"
        # jscpd can finish without writing a report when it has no duplicate to
        # tell of. Only its own word that detection finished (`_run` has already
        # required exit code 0) makes a missing report mean none.
        if not written.exists() and _DETECTION_FINISHED in done.stdout:
            return
        data = json.loads(written.read_text(encoding="utf-8"))
        clones = [_clone(copy, item) for item in data["duplicates"]]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        scanned = sum(len(names) for _, _, names in os.walk(copy))
        raise AnalyzerError(
            f"unreadable jscpd output: {exc!r}\n"
            f"files in the scanned copy: {scanned}\n"
            f"report directory: {_listing(report)}\n"
            f"{_console(done)}"
        ) from exc
    for tokens, sides in clones:
        yield from _clone_findings(root, tokens, sides)


def _clone_findings(
    root: Path, tokens: int, sides: list[tuple[str, int, int]]
) -> Iterator[Finding]:
    """One finding for each of the two places a duplicate stands."""
    for (rel, start, end), (other, other_start, _) in (sides, sides[::-1]):
        yield Finding(
            analyzer="jscpd",
            rule="duplication",
            file=rel,
            line=start,
            code=_snippet(root / rel, start, end),
            message=limit_message("duplication", tokens, DUPLICATE_TOKENS),
            # Safe to name: the gate scans each role's view on its own, so
            # whoever sees one place sees the other.
            fix=(
                f"The block also stands at {other}:{other_start}. "
                "Extract it into one shared definition and use it."
            ),
            fingerprint=_fingerprint(root / rel, start, end),
        )


def _clone(copy: Path, item: dict) -> tuple[int, list[tuple[str, int, int]]]:
    """A reported duplicate: its token count and the two places it stands."""
    sides = [
        (
            Path(item[key]["name"]).resolve().relative_to(copy).as_posix(),
            int(item[key]["start"]),
            int(item[key]["end"]),
        )
        for key in ("firstFile", "secondFile")
    ]
    return _count_tokens(item["fragment"], item.get("format", "")), sides


def _count_tokens(fragment: str, language: str) -> int:
    """The block's lexical tokens. jscpd found it, so it has at least the limit."""
    comment = r"#[^\n]*" if language in _HASH_COMMENTS else r"//[^\n]*|/\*.*?\*/"
    code = re.sub(
        rf"({_STRING})|{comment}",
        lambda found: found.group(1) or " ",
        fragment,
        flags=re.DOTALL,
    )
    return max(len(_TOKEN.findall(code)), DUPLICATE_TOKENS)


# ── Opengrep ─────────────────────────────────────────────────────────────────


def _rules() -> Path:
    """The factory's rules: beside this module, or where the repository has them."""
    here = Path(__file__).resolve().parent
    shipped = here / "opengrep-rules"
    return shipped if shipped.is_dir() else here.parent / "analyzers" / "opengrep-rules"


def _opengrep(root: Path, copy: Path, files: list[str]) -> Iterator[Finding]:
    targets = [str(copy / rel) for rel in files if Path(rel).suffix.lower() in _RULED_SUFFIXES]
    # An empty file of our own replaces the default list, which skips tests and vendor.
    (copy / ".semgrepignore").write_text("", encoding="utf-8")
    command = ["scan", "--config", str(_rules()), *_OPENGREP_OPTIONS]
    for start in range(0, len(targets), _OPENGREP_BATCH):
        batch = targets[start : start + _OPENGREP_BATCH]
        done = _run("opengrep", [*command, *batch], copy)
        yield from _matches(root, copy, done)


def _matches(root: Path, copy: Path, done: subprocess.CompletedProcess[str]) -> list[Finding]:
    try:
        data = json.loads(done.stdout)
        # A warning counts too: a file that was parsed in part was not scanned in full.
        failed = [error for error in data["errors"] if error["level"] != "info"]
        if failed:
            raise AnalyzerError(f"opengrep could not finish: {json.dumps(failed)[:2000]}")
        return [_match(root, copy, item) for item in _reported(copy, data["results"])]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AnalyzerError(f"unreadable opengrep output: {exc!r}\n{_console(done)}") from exc


def _reported(copy: Path, items: list[dict]) -> Iterator[dict]:
    """The matches that are findings.

    A rule with a `max_depth` matches every block, and only those enclosed by
    that many others of the rule are findings. All other matches are findings.
    """
    blocks: dict[tuple[str, str], list[dict]] = {}
    for item in items:
        if "max_depth" not in item["extra"]["metadata"]:
            yield item
            continue
        blocks.setdefault((item["path"], item["check_id"]), []).append(item)
    for (path, _), found in blocks.items():
        source = (copy / path).read_bytes()
        whole = [_whole_block(source, item) for item in found]
        spans = {(item["start"]["offset"], item["end"]["offset"]): item for item in whole}
        yield from _too_deep(source, spans)


@functools.lru_cache(maxsize=1)
def _blanked(hidden: re.Pattern[bytes], source: bytes) -> bytes:
    """The source with strings and comments as spaces, at the same offsets."""
    return hidden.sub(lambda found: re.sub(rb"[^\n]", b" ", found[0]), source)


def _indented_end(code: bytes, start: int) -> int:
    """Where the block ends that the line at `start` opens, told by indentation."""
    offset = code.rfind(b"\n", 0, start) + 1
    end, indent, open_brackets = start, None, 0
    for line in code[offset:].split(b"\n"):
        text = line.lstrip()
        width = len(line) - len(text)
        if indent is None:
            indent = width
        elif (
            text
            and not open_brackets
            and width <= indent
            and (width < indent or not text.startswith((b"except", b"finally", b"else")))
        ):
            break
        open_brackets += sum(map(text.count, (b"(", b"[", b"{")))
        open_brackets -= sum(map(text.count, (b")", b"]", b"}")))
        offset += len(line) + 1
        if text:
            end = offset - 1
    return end


def _braced_end(code: bytes, start: int) -> int:
    """Where the first braces after `start` close that stand in no other bracket."""
    depth = 0
    for found in re.compile(rb"[()\[\]{}]").finditer(code, start):
        if found[0] in (b"(", b"[", b"{"):
            depth += 1
            continue
        depth -= 1
        if depth == 0 and found[0] == b"}":
            return found.end()
    return len(code)


# The blocks of which a rule matches the keyword alone, because no code pattern
# stands for all their forms: what hides brackets and indentation, and what finds
# the block's end.
_KEYWORD_BLOCKS = {
    b"try": (
        re.compile(
            rb'"""(?:\\.|[^\\])*?"""|\'\'\'(?:\\.|[^\\])*?\'\'\''
            rb'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|#[^\n]*',
            re.DOTALL,
        ),
        _indented_end,
    ),
    b"switch": (
        # An escape outside a string stands in a regular expression.
        re.compile(
            rb'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|`(?:\\.|[^`\\])*`'
            rb"|//[^\n]*|/\*.*?\*/|\\.",
            re.DOTALL,
        ),
        _braced_end,
    ),
}


def _whole_block(source: bytes, item: dict) -> dict:
    """The match over its whole block."""
    start = item["start"]["offset"]
    keyword = source[start : item["end"]["offset"]].strip()
    if keyword not in _KEYWORD_BLOCKS:
        return item
    hidden, block_end = _KEYWORD_BLOCKS[keyword]
    end = block_end(_blanked(hidden, source), start)
    return {**item, "end": {"offset": end, "line": source.count(b"\n", 0, end) + 1}}


def _too_deep(source: bytes, found: dict[tuple[int, int], dict]) -> Iterator[dict]:
    """The blocks of one file, by their spans, that are nested too deeply."""
    ends: list[int] = []
    for start, end in sorted(found, key=lambda span: (span[0], -span[1])):
        # `elif` and `else if` continue a block and add no level.
        if source.startswith(b"elif", start) or source[:start].rstrip().endswith(b"else"):
            continue
        while ends and ends[-1] <= start:
            ends.pop()
        item = found[start, end]
        if len(ends) >= item["extra"]["metadata"]["max_depth"]:
            yield item
        ends.append(end)


def _match(root: Path, copy: Path, item: dict) -> Finding:
    rel = (copy / item["path"]).resolve().relative_to(copy).as_posix()
    start, end = int(item["start"]["line"]), int(item["end"]["line"])
    extra = item["extra"]
    return Finding(
        analyzer="opengrep",
        # Opengrep puts the rule folder's path in front of the ID.
        rule=item["check_id"].rsplit(".", 1)[-1],
        file=rel,
        line=start,
        code=_snippet(root / rel, start, end),
        message=extra["message"].strip(),
        fix=extra["metadata"]["fix"].strip(),
        fingerprint=_fingerprint(root / rel, start, end),
    )


def main(arguments: list[str]) -> int:
    """Print the findings of one directory as JSON; fail when a scan is incomplete."""
    try:
        findings = scan(Path(arguments[0]))
    except (AnalyzerError, OSError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    sys.stdout.write(json.dumps({"findings": [asdict(finding) for finding in findings]}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
