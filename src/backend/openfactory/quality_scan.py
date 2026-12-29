"""Run the quality analyzers over a directory and normalize their findings.

This module is the whole program of the `openfactory-quality` image, so it uses
the standard library alone. The limits and the analyzer configuration are the
factory's: nothing in the scanned tree changes them.
"""

from __future__ import annotations

import csv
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

_SKIPPED_DIRS = frozenset({".git", ".openfactory"})
# Comments that switch an analyzer off, and what the scanned copy carries instead.
_MARKERS = (
    (re.compile(rb"jscpd:ignore"), rb"jscpd_ignore"),
    (re.compile(rb"lizard(\s+)forgiv"), rb"lizard_\1forgiv"),
    (re.compile(rb"GENERATED CODE"), rb"GENERATED_CODE"),
)
# Lizard reads any file it is handed as C, so it is handed only what it knows.
_LIZARD_SUFFIXES = frozenset(
    {
        ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".mm", ".m", ".cs", ".gd", ".go", ".java",
        ".js", ".cjs", ".mjs", ".jsx", ".ts", ".tsx", ".vue", ".kt", ".kts", ".lua",
        ".f", ".f70", ".f90", ".f95", ".f03", ".f08", ".for", ".ftn", ".php", ".pl", ".pm",
        ".py", ".r", ".rb", ".rs", ".scala", ".sbl", ".swift", ".tnsdl", ".ttcn", ".ttcn3",
        ".zig", ".st", ".sol", ".erl", ".hrl", ".es", ".escript",
    }
)
_LIZARD_BATCH = 200
_LIZARD_COLUMNS = 11
_SNIPPET_LINES = 20
_SNIPPET_LINE_LENGTH = 200
_TIMEOUT = 1800
# How much of each output stream an error about an analyzer quotes.
_CONSOLE_TAIL = 1500
_LISTED_ENTRIES = 10
# What jscpd prints once its detection has run to the end.
_DETECTION_FINISHED = "Detection time"
_HASH_COMMENTS = frozenset({"python", "ruby", "bash", "perl", "r", "yaml", "toml", "makefile"})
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
    """One breach of one limit, in one place."""

    analyzer: str
    rule: str
    file: str
    line: int
    code: str
    measured: int
    required: int
    fix: str
    # Identifies the whole flagged code, wherever its lines stand.
    fingerprint: str = ""


def scan(root: Path) -> list[Finding]:
    """Every finding in `root`, which is read and never written; [] when clean."""
    root = Path(root).resolve()
    with tempfile.TemporaryDirectory(prefix="openfactory-quality-") as temporary:
        work = Path(temporary).resolve()
        copy = work / "tree"
        files = _copy_tree(root, copy)
        if not files:
            return []
        findings = [*_lizard(root, copy, work, files), *_jscpd(root, copy, work)]
    return sorted(set(findings), key=lambda item: (item.file, item.line, item.rule))


def _source_files(root: Path) -> Iterator[str]:
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(entry for entry in dirs if entry not in _SKIPPED_DIRS)
        for name in sorted(names):
            path = Path(base, name)
            # `.gitignore` would let the project hide files from an analyzer.
            if name != ".gitignore" and path.is_file() and not path.is_symlink():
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
    """What an analyzer call ended with, short enough for an error message."""
    return (
        f"exit code {done.returncode}\n"
        f"stdout: {done.stdout.strip()[-_CONSOLE_TAIL:] or '(empty)'}\n"
        f"stderr: {done.stderr.strip()[-_CONSOLE_TAIL:] or '(empty)'}"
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


def _run(program: str, arguments: list[str], work: Path) -> subprocess.CompletedProcess[str]:
    """One analyzer call, from a directory that holds no project configuration."""
    binary = shutil.which(program)
    if binary is None:
        raise AnalyzerError(f"{program} is not installed")
    try:
        done = subprocess.run(
            [binary, *arguments],
            cwd=work,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AnalyzerError(f"{program} could not run: {exc}") from exc
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[-2000:]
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
                measured=measured,
                required=required,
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
            measured=tokens,
            required=DUPLICATE_TOKENS,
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
