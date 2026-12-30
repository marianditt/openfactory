"""Rust crates and workspaces."""

from __future__ import annotations

from .base import Commands, Language, Project

# Part of the checks image: nextest writes JUnit only when a file tells it to.
_NEXTEST_CONFIG = "/opt/openfactory/nextest.toml"


def _commands(project: Project) -> Commands:
    locked = " --locked" if project.has("Cargo.lock") else ""
    nextest = f"cargo nextest run --workspace --no-fail-fast --no-tests=pass{locked}"
    tests = {"nextest": f"{nextest} --tool-config-file openfactory:{_NEXTEST_CONFIG}"}
    if project.has("**/src/lib.rs"):
        # The examples in the documentation, which nextest does not run.
        tests["doctest"] = f"cargo test --workspace --doc{locked}"
    return Commands(
        install=f"cargo fetch{locked}",
        static={"clippy": f"cargo clippy --workspace --all-targets{locked} -- -D warnings"},
        tests=tests,
        results=("target/nextest/*/openfactory-results.xml",),
    )


RUST = Language("Rust", ("Cargo.toml",), _commands, scope="outermost")
