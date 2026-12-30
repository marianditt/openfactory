"""Go modules."""

from __future__ import annotations

from .base import RESULTS, Commands, Language, Project

# Linters that a module can name as a tool of its own in go.mod.
_STATIC = {
    "staticcheck": ("honnef.co/go/tools/cmd/staticcheck", "go tool staticcheck ./..."),
    "golangci-lint": ("/cmd/golangci-lint", "go tool golangci-lint run ./..."),
}


def _commands(project: Project) -> Commands:
    module = project.text("go.mod")
    return Commands(
        install="go mod download",
        static={
            "vet": "go vet ./...",
            **{tool: command for tool, (path, command) in _STATIC.items() if path in module},
        },
        # Part of the checks image: `go test` cannot write its results as JUnit.
        tests={"test": f"gotestsum --format standard-verbose --junitfile {RESULTS} ./..."},
    )


GO = Language("Go", ("go.mod",), _commands)
