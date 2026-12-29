"""Which quality findings a human has excepted.

Exceptions live in the factory database, per repository. Nothing here reads the
workspace, so neither a repository file nor an agent can create or widen one.
"""

from __future__ import annotations

import re
from datetime import date

from .layout import glob_error, glob_matches
from .models import QualityException, utcnow
from .quality_scan import Finding


def today() -> date:
    """The clock for expiry."""
    return utcnow().date()


def check_glob(glob: str) -> None:
    """A `ValueError` for a path pattern that cannot be matched."""
    error = glob_error(glob)
    if error:
        raise ValueError(f"invalid path pattern {glob!r}: it has {error}")
    try:
        glob_matches(glob, "file")
    except re.error as exc:
        raise ValueError(f"invalid path pattern {glob!r}: {exc}") from exc


def _matches(exception: QualityException, finding: Finding) -> bool:
    if exception.scope == "path":
        return glob_matches(exception.path, finding.file)
    if exception.rule != finding.rule:
        return False
    if exception.scope == "rule":
        return glob_matches(exception.path, finding.file)
    return (exception.file, exception.fingerprint) == (finding.file, finding.fingerprint)


def remaining_findings(
    findings: list[Finding], exceptions: list[QualityException]
) -> list[Finding]:
    """The findings no unexpired exception covers; the expiry day still counts."""
    day = today()
    active = [item for item in exceptions if item.expires_on is None or day <= item.expires_on]
    return [
        finding for finding in findings if not any(_matches(item, finding) for item in active)
    ]
