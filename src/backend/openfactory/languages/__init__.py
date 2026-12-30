"""The checks and tests of a project, found from its own files (ADR 0044).

OpenFactory knows the common languages. Each one says which native file makes
a directory a project, and builds the commands from what that file declares:
nothing is configured a second time, in OpenFactory or in the repository. To
support another language, add a module like the ones here and list it below.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..layout import parse_layout
from ..models import CheckSpec
from .base import Language, Project, upwards
from .cpp import CPP
from .dotnet import DOTNET
from .go import GO
from .java import GRADLE, MAVEN
from .javascript import JAVASCRIPT
from .python import PYTHON
from .ros import ROS
from .rust import RUST

LANGUAGES: tuple[Language, ...] = (
    ROS,
    PYTHON,
    GO,
    JAVASCRIPT,
    RUST,
    MAVEN,
    GRADLE,
    DOTNET,
    CPP,
)


def _directory(root: Path, project: Path, language: Language) -> Path:
    """Where a language's commands for this project run."""
    if language.scope == "project":
        return project
    if language.scope == "repository":
        return root
    return [parent for parent in upwards(root, project) if language.claims(parent)][-1]


def _app_projects(root: Path, path: str) -> list[tuple[Language, Path]]:
    """What builds one app: the languages of the closest project, and where they run.

    Only the closest directory counts. A repository's root often has files that
    configure tools or name the members of a workspace, and builds nothing.
    """
    for project in upwards(root, root / path):
        found = [language for language in LANGUAGES if language.claims(project)]
        if found:
            alone = [language for language in found if language.exclusive]
            return [(item, _directory(root, project, item)) for item in alone or found]
    return []


def _specs(app: str, language: Language, root: Path, directory: Path) -> list[CheckSpec]:
    commands = language.commands(Project(root, directory))
    steps = [("precommit", name, command, ()) for name, command in commands.static.items()]
    steps += [
        ("prepush", name, command, commands.results)
        for name, command in commands.tests.items()
    ]
    if steps and commands.install:
        steps.insert(0, ("setup", "install", commands.install, ()))
    # Names files and containers.
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", app)[:40]
    return [
        CheckSpec(
            name=f"{label}-{name}",
            command=command,
            stage=stage,
            directory=str(directory.relative_to(root)),
            results=list(results),
        )
        for stage, name, command, results in steps
    ]


def project_checks(root: Path) -> list[CheckSpec]:
    """Every command that judges the repository: installs, static checks, tests.

    Apps that share a project are checked once, under the first one's name.
    """
    specs: list[CheckSpec] = []
    seen: set[tuple[str, Path]] = set()
    for app in parse_layout(root).apps:
        for language, directory in _app_projects(root, app.path):
            if (language.name, directory) not in seen:
                seen.add((language.name, directory))
                specs += _specs(app.name, language, root, directory)
    return sorted(specs, key=lambda spec: ("setup", "precommit", "prepush").index(spec.stage))


def unknown_apps(root: Path) -> list[str]:
    """The apps that no known language builds, so nothing can check them."""
    return [app.name for app in parse_layout(root).apps if not _app_projects(root, app.path)]
