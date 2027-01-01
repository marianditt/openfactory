"""Real analyzer scans of small example projects.

Starting the analyzers takes seconds, so the same project is scanned only once
per test run. That is safe: a scan depends on nothing but the files' content.
"""

from __future__ import annotations

import functools
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from openfactory.quality import Finding, scan

# A project, as the content of each file by its path.
Files = dict[str, str]

_NO_MATCHES = """#!/bin/sh
echo '{"results": [], "errors": []}'
"""


def write_files(root: Path, files: Files) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def findings_in(files: Files) -> list[Finding]:
    """What all analyzers report: the limits and the source rules."""
    return list(_scanned(tuple(files.items())))


def limit_findings_in(files: Files) -> list[Finding]:
    """What breaks a limit: complexity, length, parameters, or duplication.

    Takes one second instead of eight, because the source rules are left out.
    """
    with without_source_rules():
        return list(_scanned(tuple(files.items()), rules=False))


@contextmanager
def without_source_rules() -> Iterator[None]:
    """Put an `opengrep` that never finds anything in front of the real one."""
    with tempfile.TemporaryDirectory() as folder, pytest.MonkeyPatch.context() as patch:
        stand_in = Path(folder, "opengrep")
        stand_in.write_text(_NO_MATCHES, encoding="utf-8")
        stand_in.chmod(0o755)
        patch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        yield


@functools.cache
def _scanned(files: tuple[tuple[str, str], ...], *, rules: bool = True) -> tuple[Finding, ...]:  # noqa: ARG001 - keeps both kinds of scan apart in the cache
    with tempfile.TemporaryDirectory() as folder:
        return tuple(scan(write_files(Path(folder), dict(files))))
