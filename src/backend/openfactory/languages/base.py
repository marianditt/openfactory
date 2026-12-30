"""What OpenFactory knows about a language, and how it finds a project's files."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

# Where a test command leaves its results when the language has no place of its
# own for them. The gate runs in a throwaway copy, so the name cannot collide.
RESULTS = "openfactory-results.xml"


@dataclass(frozen=True)
class Project:
    """One project directory inside the repository at ``root``."""

    root: Path
    directory: Path

    def has(self, pattern: str) -> bool:
        return any(self.directory.glob(pattern))

    def text(self, name: str) -> str:
        """The content of one of the project's files, '' without it."""
        return _text(self.directory / name)

    def toml(self, name: str) -> dict:
        """A TOML file; {} for a broken one, which its own tool reports best."""
        try:
            return tomllib.loads(self.text(name))
        except ValueError:
            return {}

    def above(self, name: str) -> list[Path]:
        """Every file of that name in the project and around it, closest first."""
        candidates = [parent / name for parent in upwards(self.root, self.directory)]
        return [path for path in candidates if path.is_file()]


@dataclass(frozen=True)
class Commands:
    """What one project runs, in its own directory; steps are name to command."""

    # Makes the other commands possible; runs before both gates.
    install: str = ""
    # Judges the code without running it.
    static: dict[str, str] = field(default_factory=dict)
    tests: dict[str, str] = field(default_factory=dict)
    # Globs of the files in which the tests leave their results.
    results: tuple[str, ...] = (RESULTS,)


@dataclass(frozen=True)
class Language:
    """How the projects of one language are recognized, built, linted, and tested."""

    name: str
    # A directory with one of these files, given as globs, is a project.
    files: tuple[str, ...]
    commands: Callable[[Project], Commands]
    # Where the commands run: in the project itself, in the outermost project
    # around it, which builds the ones inside, or at the repository's root.
    scope: Literal["project", "outermost", "repository"] = "project"
    # Only this language can build its projects, whatever else they look like.
    exclusive: bool = False

    def claims(self, directory: Path) -> bool:
        return any(any(directory.glob(pattern)) for pattern in self.files)


def _text(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def read_json(path: Path) -> dict:
    """A JSON object; {} for a broken file, which its own tool reports best."""
    try:
        data = json.loads(_text(path))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def upwards(root: Path, directory: Path) -> Iterator[Path]:
    """The directory and every one around it, up to the root."""
    yield directory
    while directory != root:
        directory = directory.parent
        yield directory
