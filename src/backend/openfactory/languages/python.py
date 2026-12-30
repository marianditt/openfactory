"""Python projects with a ``pyproject.toml``, run by uv."""

from __future__ import annotations

import re

from .base import RESULTS, Commands, Language, Project

_STATIC = {"ruff": "ruff check .", "mypy": "mypy .", "pyright": "pyright"}


def _groups(pyproject: dict) -> list[list]:
    """Every list of dependencies in the file."""
    project, uv = pyproject.get("project", {}), pyproject.get("tool", {}).get("uv", {})
    return [
        project.get("dependencies", []),
        *project.get("optional-dependencies", {}).values(),
        *pyproject.get("dependency-groups", {}).values(),
        uv.get("dev-dependencies", []),
    ]


def _declared(pyproject: dict) -> set[str]:
    """The packages that the project depends on in any group, and the tools it configures."""
    # An entry that includes another group is no string.
    packages = [entry for group in _groups(pyproject) for entry in group if isinstance(entry, str)]
    names = {re.split(r"[^\w.-]", entry.strip(), maxsplit=1)[0] for entry in packages}
    return names | set(pyproject.get("tool", {}))


def _commands(project: Project) -> Commands:
    declared = _declared(project.toml("pyproject.toml"))
    locked = " --locked" if project.above("uv.lock") else ""
    return Commands(
        install=f"uv sync --all-extras --all-groups{locked}",
        static={
            tool: f"uv run --no-sync {command}"
            for tool, command in _STATIC.items()
            if tool in declared
        },
        tests={"pytest": f"uv run --no-sync pytest --junitxml={RESULTS}"},
    )


PYTHON = Language("Python", ("pyproject.toml",), _commands)
