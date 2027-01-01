"""One-file samples of the source rules, all scanned together.

A test takes its samples as parameters and asks the `findings_of` fixture about
them. The first question scans the samples of every selected test at once, each
in a folder of its own. A new sample needs nothing but a new parameter.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import pytest
from analyzer_scans import findings_in

from openfactory.quality import Finding

FIXTURES = Path(__file__).parent / "quality_rules"


@dataclass(frozen=True)
class Sample:
    """A file that one rule is tested with."""

    rule: str
    file: str
    content: str

    def lines_with(self, *texts: str) -> set[int]:
        """The numbers of the lines that contain any of the texts."""
        lines = enumerate(self.content.splitlines(), start=1)
        return {number for number, line in lines if any(text in line for text in texts)}


def stored(rule: str, name: str) -> str:
    """The content of `quality_rules/<rule>/<name>.fixture`."""
    return (FIXTURES / rule / f"{name}.fixture").read_text(encoding="utf-8")


def scan_together(samples: list[Sample]) -> dict[Sample, list[Finding]]:
    """Every sample's findings, of all rules."""
    # The rule in the folder's name tells which sample an analyzer error is about.
    folders = {f"{index}-{sample.rule}": sample for index, sample in enumerate(samples)}
    files = {f"{folder}/{sample.file}": sample.content for folder, sample in folders.items()}
    found = defaultdict(list)
    for finding in findings_in(files):
        found[folders[finding.file.split("/")[0]]].append(finding)
    return {sample: found[sample] for sample in samples}


def samples_of(items: list[pytest.Item]) -> list[Sample]:
    """Every sample that is a parameter of one of the tests, once each."""
    parameters = [
        value
        for item in items
        if hasattr(item, "callspec")
        for value in item.callspec.params.values()
    ]
    return list(dict.fromkeys(value for value in parameters if isinstance(value, Sample)))
