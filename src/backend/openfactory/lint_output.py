"""What a linter or a compiler found, read from what it printed.

The common tools print a file, a line, and a message, each in one of a few
shapes. Reading those needs no format of a tool's own, so it works for a
project's own `lint` script as well. What has no such shape is no finding: the
command's complete output has it.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

_WARNING = "warning"
# A line that begins with the place: "a.py:1:8: F401 …" or, by pyright, "a.py:1:8 - error: …"
_COLONS = re.compile(
    r"^\s*(?P<file>[^\s:][^:]*):(?P<line>\d+)(?::\d+)?(?::| -)\s+(?P<text>\S.*)$"
)
# The same by TypeScript and .NET: "a.ts(1,8): error TS2304: …"
_BRACKETS = re.compile(r"^\s*(?P<file>\S.*?)\((?P<line>\d+)(?:,\d+)*\)\s*:\s+(?P<text>\S.*)$")
# ESLint: the file alone, and below it "  1:8  error  …  no-undef"
_BELOW_FILE = re.compile(
    r"^\s+(?P<line>\d+):\d+\s+(?P<text>(?:error|warning)\s+\S.*?(?:\s{2,}(?P<rule>\S+))?)\s*$"
)
# Rust and Ruff: the message, and below it " --> a.rs:1:8"
_HEADLINE = re.compile(r"^(?:(?:error|warning)(?:\[\w+\])?:|[A-Z]+\d+)\s+\S.*$")
_ARROW = re.compile(r"^\s*-->\s+(?P<file>\S.*?):(?P<line>\d+):\d+\s*$")
# Biome: "a.ts:1:8 lint/style/useConst ━━━", and its cross or "!" below it
_BIOME = re.compile(r"^(?P<file>\S.*?):(?P<line>\d+):\d+ (?P<rule>[a-z]+/\S+)")
_BIOME_TEXT = re.compile(r"^\s+(?P<sign>[\u00d7!])\s+(?P<text>\S.*)$")

_SEVERITY = re.compile(r"^(?P<word>fatal error|error|warning|note|info|information|hint)\b")
_RULES = (
    re.compile(r"^(?:error|warning)\[(\w+)\]"),
    # Before the message: "F401 …", "error TS2304: …"
    re.compile(r"^(?:(?:error|warning)\s+)?([A-Z]+\d+)\b"),
    # Behind it: "… [arg-type]", "… (SA4006)", "… (reportMissingImports)"
    re.compile(r"[\[(]([A-Za-z][\w@/.-]*)[\])]$"),
)


@dataclass(frozen=True)
class CodeFinding:
    file: str
    line: int
    # As it was printed.
    message: str
    rule: str | None = None


@dataclass(frozen=True)
class _Printed:
    """A finding before its file is known to be one of the project's."""

    file: str
    line: int
    text: str
    rule: str | None = None
    warning: bool = False


def _rule_in(text: str) -> str | None:
    found = (pattern.search(text) for pattern in _RULES)
    return next((match[1] for match in found if match), None)


def _finding(file: str, line: str, text: str, rule: str | None = None) -> _Printed:
    said = _SEVERITY.match(text)
    warning = bool(said) and said["word"] == _WARNING
    return _Printed(file, int(line), text, rule or _rule_in(text), warning)


def _is_remark(text: str) -> bool:
    """Whether the line explains the finding before it."""
    said = _SEVERITY.match(text)
    return bool(said) and said["word"] not in (_WARNING, "error", "fatal error")


class _Reader:
    """Reads the output line by line; some findings span two or more."""

    def __init__(self) -> None:
        # A line that may be the file of the ones below it.
        self.file = ""
        self.headline = ""
        self.biome: re.Match | None = None

    def read(self, line: str) -> _Printed | None:
        for one_line in (_COLONS, _BRACKETS):
            if match := one_line.match(line):
                text = match["text"]
                return None if _is_remark(text) else _finding(match["file"], match["line"], text)
        return self._over_lines(line)

    def _over_lines(self, line: str) -> _Printed | None:
        if match := _BELOW_FILE.match(line):
            return _finding(self.file, match["line"], match["text"], match["rule"])
        if match := _ARROW.match(line):
            # Only the first place is the finding's; others explain it.
            headline, self.headline = self.headline, ""
            return _finding(match["file"], match["line"], headline) if headline else None
        if self.biome and (match := _BIOME_TEXT.match(line)):
            place, self.biome = self.biome, None
            warning = match["sign"] == "!"
            return _Printed(place["file"], int(place["line"]), match["text"], place["rule"], warning)
        self._remember(line)
        return None

    def _remember(self, line: str) -> None:
        if match := _BIOME.match(line):
            self.biome = match
        elif _HEADLINE.match(line):
            self.headline = line.strip()
        elif line and not line[0].isspace():
            self.file = line.strip()


def _place(root: Path, directory: Path, file: str) -> str | None:
    """The file's path in the repository; None when it is none of its files.

    Tools name it from where they ran, and some with the whole path that it has
    in their container, where the repository is `/workspace`.
    """
    inside = file.removeprefix("/workspace/")
    path = Path(os.path.normpath((root if inside != file else directory) / inside))
    if not path.is_relative_to(root) or path.is_symlink() or not path.is_file():
        return None
    return str(path.relative_to(root))


def _located(root: Path, directory: Path, printed: list[_Printed]) -> Iterator[CodeFinding]:
    for item in printed:
        if (file := _place(root, directory, item.file)) and item.line:
            yield CodeFinding(file, item.line, item.text, item.rule)


def read_findings(output: str, root: Path, directory: Path) -> list[CodeFinding]:
    """What a failed command found, each once, in the order it was printed.

    `root` is the repository, and `directory` where the command ran. Warnings
    count only when there is nothing worse: something made the command fail.
    """
    reader = _Reader()
    printed = [found for line in output.split("\n") if (found := reader.read(line.rstrip()))]
    errors = [item for item in printed if not item.warning]
    return list(dict.fromkeys(_located(root, directory, errors or printed)))
