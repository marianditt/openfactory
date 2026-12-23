"""Gate reports reduced to the implementer's view.

The implementer codes against the orchestrator's brief and never sees the
tester's tests (see ``openfactory.views``): no declared test path is in
its view, and a failing gate report is the one channel that could break
that blindness — a check's raw output can quote test paths, test names,
and lines from test files. Before any of it reaches the implementer's
session, the report is reduced to a deterministic allowlist:

- the failing check's name and status — the failure class;
- the source paths and line numbers the output names — and only ones
  that classify as non-test *and* exist in the workspace.

Nothing else crosses: raw command output, prose, tracebacks, and every
line that cannot be classified are dropped, and a line that names a
test path takes nothing with it. The filter fails closed — a wrong
silence is recoverable, a leaked test is not — so a layout that cannot
be read mid-run yields the failure class alone, never a path. The
unsanitized report stays with the roles that may see it: the gate
itself, the commit, the reviewer, and the human.
"""

from __future__ import annotations

import re
from pathlib import Path

from .layout import Layout, LayoutError, parse_layout

# `Check "name" failed:` — the gate report's own block headers.
_CHECK_HEADER = re.compile(r'^Check "([^"]+)" failed:\s*$')
# A repo-relative path candidate: at least two segments, no whitespace.
# Single-segment names are deliberately not candidates — nothing vouches
# for a bare filename, so they are dropped like every other raw token.
_PATH_TOKEN = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")
# The line number a check names right after a path: `:12`, `:12:5`, or
# python's `", line 12"` traceback form (the quotes and commas around it
# are punctuation, not part of the path).
_LINE_SUFFIX = re.compile(r"""(?::(\d+)(?::\d+)*)|(?:[',"\s]*line\s+(\d+))""")
# Enough references for any honest report; the rest fold away.
_MAX_REFERENCES = 40

_NO_REFERENCES = "No source finding survived the filter."


def _references(line: str, layout: Layout, workspace: Path) -> list[str] | None:
    """The source references one report line may contribute, or ``None``.

    ``None`` means the line is dropped whole — it names a test path, so
    nothing it says may cross. An empty list means the line carried
    nothing classifiable. A candidate survives only when the layout
    classifies it as non-test *and* it exists as a file in the
    workspace: a token that fails either test is raw output, and raw
    output never crosses.
    """
    references: list[str] = []
    for match in _PATH_TOKEN.finditer(line):
        token = match.group(0)
        if token.startswith("./"):
            token = token[2:]
        # Only the trailing edge: sentence punctuation, never a leading
        # dot — `.github/workflows/ci.yml` is a real path, not prose.
        token = token.rstrip(".,;:'\"")
        if not token:
            continue
        classified = layout.classify(token)
        if classified is not None and classified.kind == "test":
            return None
        if not (workspace / token).is_file():
            continue
        reference = token
        numbered = _LINE_SUFFIX.match(line, match.end())
        if numbered:
            reference = f"{token}:{numbered.group(1) or numbered.group(2)}"
        if reference not in references:
            references.append(reference)
    return references


def sanitize_report(report: str, workspace: Path) -> str:
    """The report reduced to what the implementer may see.

    The workspace's own layout manifest decides what classifies as a
    test; it is parsed, never re-validated, because the run is midway
    through changing the tree. A manifest that cannot be read fails
    closed: the failure class survives, every path is withheld.
    """
    workspace = Path(workspace)
    try:
        layout = parse_layout(workspace)
    except LayoutError:
        layout = None
    sanitized: list[str] = []
    name = ""
    references: list[str] = []

    def flush() -> None:
        if not name:
            return
        if references:
            listing = "\n".join(f"- {ref}" for ref in references[:_MAX_REFERENCES])
            if len(references) > _MAX_REFERENCES:
                listing += f"\n- … and {len(references) - _MAX_REFERENCES} more"
            sanitized.append(f'Check "{name}" failed.\n{listing}')
        else:
            sanitized.append(f'Check "{name}" failed.\n{_NO_REFERENCES}')

    for line in report.splitlines():
        header = _CHECK_HEADER.match(line.strip())
        if header:
            flush()
            name = header.group(1)
            references = []
            continue
        if not name:
            # Output before any check header is raw residue; drop it.
            continue
        if layout is None:
            # Fail closed: without the contract nothing classifies, so
            # no path may cross — the failure class alone survives.
            continue
        found = _references(line, layout, workspace)
        if found is None:
            continue
        for reference in found:
            if reference not in references:
                references.append(reference)
    flush()
    return "\n\n".join(sanitized)
