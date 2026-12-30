"""JavaScript and TypeScript packages, run by the package manager they use."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .base import RESULTS, Commands, Language, Project, read_json

JEST_RESULTS = "openfactory-results.json"
# What `npm init` writes for a package without tests.
_NO_TESTS = "no test specified"


@dataclass(frozen=True)
class _Manager:
    install: str
    # Installs exactly what the lockfile says.
    install_locked: str
    # Runs a program of an installed package.
    execute: str
    script: str


_MANAGERS = {
    "pnpm": _Manager("pnpm install", "pnpm install --frozen-lockfile", "pnpm exec", "pnpm run"),
    "yarn": _Manager("yarn install", "yarn install --immutable", "yarn run", "yarn run"),
    "bun": _Manager("bun install", "bun install --frozen-lockfile", "bun run", "bun run"),
    "npm": _Manager("npm install", "npm ci", "npx --no-install", "npm run"),
}
_LOCKFILES = {
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "bun.lock": "bun",
    "bun.lockb": "bun",
    "package-lock.json": "npm",
}


def _manager(project: Project, packages: list[dict]) -> tuple[_Manager, str]:
    """The package manager and its install command."""
    locks = {name: file for file, name in _LOCKFILES.items() if project.above(file)}
    named = [str(package.get("packageManager") or "").split("@")[0] for package in packages]
    name = next((name for name in (*named, *locks) if name in _MANAGERS), "npm")
    manager = _MANAGERS[name]
    if name not in locks:
        return manager, manager.install
    if name == "yarn" and "__metadata:" not in project.above("yarn.lock")[0].read_text("utf-8"):
        # Yarn 1 has its own word for it.
        return manager, "yarn install --frozen-lockfile"
    return manager, manager.install_locked


def _static(project: Project, manager: _Manager, scripts: dict, declared: set[str]) -> dict:
    """The package's own scripts, else the linter and the compiler it depends on."""
    steps = {name: f"{manager.script} {name}" for name in ("lint", "typecheck") if name in scripts}
    if "lint" not in steps and "eslint" in declared:
        steps["eslint"] = f"{manager.execute} eslint ."
    if "lint" not in steps and "@biomejs/biome" in declared:
        steps["biome"] = f"{manager.execute} biome check ."
    if "typecheck" not in steps and "typescript" in declared:
        steps |= _compiler(project, manager)
    return steps


def _compiler(project: Project, manager: _Manager) -> dict:
    if not project.has("tsconfig.json"):
        return {}
    # A file that only refers to others checks nothing without a build.
    build = "-b " if re.search(r'"references"\s*:', project.text("tsconfig.json")) else ""
    return {"tsc": f"{manager.execute} tsc {build}--noEmit"}


def _tests(manager: _Manager, scripts: dict, declared: set[str]) -> dict:
    if "vitest" in declared:
        reporters = f"--reporter=default --reporter=junit --outputFile.junit={RESULTS}"
        return {"vitest": f"{manager.execute} vitest run {reporters}"}
    if "jest" in declared:
        return {"jest": f"{manager.execute} jest --ci --json --outputFile={JEST_RESULTS}"}
    if _NO_TESTS in str(scripts.get("test", _NO_TESTS)):
        return {}
    return {"test": f"CI=true {manager.script} test"}


def _commands(project: Project) -> Commands:
    # A package of a workspace can use what the packages around it declare.
    packages = [read_json(path) for path in project.above("package.json")]
    declared = {
        name
        for package in packages
        for group in ("dependencies", "devDependencies")
        for name in package.get(group) or {}
    }
    scripts = packages[0].get("scripts") or {}
    manager, install = _manager(project, packages)
    return Commands(
        install=install,
        static=_static(project, manager, scripts, declared),
        tests=_tests(manager, scripts, declared),
        results=(RESULTS, JEST_RESULTS),
    )


JAVASCRIPT = Language("JavaScript and TypeScript", ("package.json",), _commands)
