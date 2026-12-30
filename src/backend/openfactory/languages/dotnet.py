"""C#, F#, and Visual Basic projects and solutions."""

from __future__ import annotations

from .base import Commands, Language, Project

_RESULTS_DIR = "openfactory-results"


def _commands(project: Project) -> Commands:  # noqa: ARG001 - every language has the same shape
    return Commands(
        install="dotnet restore",
        static={"build": "dotnet build --no-restore"},
        tests={"test": f"dotnet test --no-restore --logger trx --results-directory {_RESULTS_DIR}"},
        results=(f"{_RESULTS_DIR}/**/*.trx",),
    )


DOTNET = Language(
    ".NET",
    ("*.sln", "*.slnx", "*.csproj", "*.fsproj", "*.vbproj"),
    _commands,
    scope="outermost",
)
