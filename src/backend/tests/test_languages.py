"""Which commands OpenFactory builds from a project's own files."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import REPO_ROOT

from openfactory.languages import project_checks, unknown_apps


def _repository(root: Path, files: dict[str, str], *apps: str) -> Path:
    """A repository with these files; every app is a directory below `src/`."""
    for app in apps:
        (root / "src" / app).mkdir(parents=True)
    entries = "".join(f"  {app}:\n    path: src/{app}\n    tests: []\n" for app in apps)
    manifest = f"apiVersion: openfactory/v1\napps:\n{entries}"
    for name, content in {"openfactory.yaml": manifest, **files}.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _commands(root: Path) -> dict[str, str]:
    return {spec.name: spec.command for spec in project_checks(root)}


def _package(**fields) -> str:
    return json.dumps(fields)


def test_this_repository_is_checked_by_its_own_files() -> None:
    specs = project_checks(REPO_ROOT)

    assert {(spec.name, spec.stage, spec.directory) for spec in specs} >= {
        ("backend-install", "setup", "src/backend"),
        ("backend-ruff", "precommit", "src/backend"),
        ("backend-pytest", "prepush", "src/backend"),
        ("agent-tools-test", "prepush", "src/agent-tools"),
        ("cli-staticcheck", "precommit", "src/cli"),
        ("cli-vet", "precommit", "src/cli"),
        ("cli-test", "prepush", "src/cli"),
        ("frontend-eslint", "precommit", "src/frontend"),
        ("frontend-typecheck", "precommit", "src/frontend"),
        ("frontend-vitest", "prepush", "src/frontend"),
    }
    assert len({spec.name for spec in specs}) == len(specs)
    stages = [spec.stage for spec in specs]
    assert stages == sorted(stages, key=["setup", "precommit", "prepush"].index)
    assert unknown_apps(REPO_ROOT) == []


def test_python_runs_only_the_tools_the_project_declares(tmp_path: Path) -> None:
    pyproject = (
        '[project]\nname = "x"\ndependencies = ["Pyright-something"]\n'
        '[dependency-groups]\ndev = ["ruff>=0.5", {include-group = "test"}]\n'
        "[tool.mypy]\nstrict = true\n"
    )
    files = {"src/api/pyproject.toml": pyproject, "uv.lock": ""}

    assert _commands(_repository(tmp_path, files, "api")) == {
        "api-install": "uv sync --all-extras --all-groups --locked",
        "api-ruff": "uv run --no-sync ruff check .",
        "api-mypy": "uv run --no-sync mypy .",
        "api-pytest": "uv run --no-sync pytest --junitxml=openfactory-results.xml",
    }


def test_go_uses_the_linters_that_the_module_names(tmp_path: Path) -> None:
    module = "module x\n\ngo 1.25\n\ntool honnef.co/go/tools/cmd/staticcheck\n"
    commands = _commands(_repository(tmp_path, {"src/cli/go.mod": module}, "cli"))

    assert commands["cli-vet"] == "go vet ./..."
    assert commands["cli-staticcheck"] == "go tool staticcheck ./..."
    assert "cli-golangci-lint" not in commands
    assert "--junitfile openfactory-results.xml" in commands["cli-test"]


@pytest.mark.parametrize(
    ("files", "install", "prefix"),
    [
        ({"src/web/pnpm-lock.yaml": ""}, "pnpm install --frozen-lockfile", "pnpm exec"),
        ({"package-lock.json": "{}"}, "npm ci", "npx --no-install"),
        ({"yarn.lock": "__metadata:\n"}, "yarn install --immutable", "yarn run"),
        ({"yarn.lock": "# yarn lockfile v1\n"}, "yarn install --frozen-lockfile", "yarn run"),
        ({"bun.lock": ""}, "bun install --frozen-lockfile", "bun run"),
        ({}, "npm install", "npx --no-install"),
        ({"package.json": _package(packageManager="pnpm@12.8.2")}, "pnpm install", "pnpm exec"),
    ],
)
def test_javascript_uses_the_projects_package_manager(
    tmp_path: Path, files: dict[str, str], install: str, prefix: str
) -> None:
    package = _package(devDependencies={"vitest": "5", "eslint": "9", "typescript": "5"})
    files = {**files, "src/web/package.json": package, "src/web/tsconfig.json": "{}"}

    commands = _commands(_repository(tmp_path, files, "web"))

    assert commands["web-install"] == install
    assert commands["web-eslint"] == f"{prefix} eslint ."
    assert commands["web-tsc"] == f"{prefix} tsc --noEmit"
    assert commands["web-vitest"].startswith(f"{prefix} vitest run ")


def test_a_packages_own_scripts_come_before_its_tools(tmp_path: Path) -> None:
    package = _package(
        scripts={"lint": "next lint", "typecheck": "vue-tsc", "test": "node --test"},
        devDependencies={"eslint": "9", "typescript": "5"},
    )
    files = {"src/web/package.json": package, "src/web/tsconfig.json": "{}"}

    commands = _commands(_repository(tmp_path, files, "web"))

    del commands["web-install"]
    assert commands == {
        "web-lint": "npm run lint",
        "web-typecheck": "npm run typecheck",
        "web-test": "CI=true npm run test",
    }


def test_typescript_with_references_is_built(tmp_path: Path) -> None:
    files = {
        "src/web/package.json": _package(devDependencies={"typescript": "5"}),
        "src/web/tsconfig.json": '{"files": [], /* two parts */ "references": [{"path": "a"}]}',
    }
    commands = _commands(_repository(tmp_path, files, "web"))
    assert commands["web-tsc"] == "npx --no-install tsc -b --noEmit"


def test_files_around_a_project_do_not_make_it_another_one(tmp_path: Path) -> None:
    files = {"pyproject.toml": "[tool.uv.workspace]\n", "src/cli/go.mod": "module x\n"}
    names = _commands(_repository(tmp_path, files, "cli"))
    assert set(names) == {"cli-install", "cli-vet", "cli-test"}


def test_a_package_that_only_carries_tools_has_nothing_to_check(tmp_path: Path) -> None:
    package = _package(
        scripts={"test": 'echo "Error: no test specified" && exit 1'},
        devDependencies={"husky": "9"},
    )
    assert _commands(_repository(tmp_path, {"package.json": package}, "web")) == {}


@pytest.mark.parametrize(
    ("file", "steps"),
    [
        ("Cargo.toml", ["install", "clippy", "nextest"]),
        ("pom.xml", ["compile", "verify"]),
        ("settings.gradle.kts", ["check", "test"]),
        ("App.sln", ["install", "build", "test"]),
        ("CMakeLists.txt", ["build", "ctest"]),
    ],
)
def test_a_project_around_several_apps_is_checked_once(
    tmp_path: Path, file: str, steps: list[str]
) -> None:
    files = {file: "", f"src/one/{file}": "", f"src/two/{file}": ""}
    specs = project_checks(_repository(tmp_path, files, "one", "two"))
    assert [spec.name for spec in specs] == [f"one-{step}" for step in steps]
    assert {spec.directory for spec in specs} == {"."}


def test_wrappers_doctests_and_clang_tidy_are_used_when_present(tmp_path: Path) -> None:
    files = {
        "src/jvm/pom.xml": "",
        "src/jvm/mvnw": "",
        "src/crate/Cargo.toml": "",
        "src/crate/src/lib.rs": "",
        "src/native/CMakeLists.txt": "",
        "src/native/.clang-tidy": "",
    }
    commands = _commands(_repository(tmp_path, files, "jvm", "crate", "native"))
    assert commands["jvm-verify"] == "sh ./mvnw -B -ntp verify"
    assert commands["crate-doctest"] == "cargo test --workspace --doc"
    assert "native-clang-tidy" in commands


def test_a_ros_package_is_built_by_colcon_alone(tmp_path: Path) -> None:
    files = {
        "src/driver/package.xml": "",
        "src/driver/CMakeLists.txt": "",
        "src/planner/package.xml": "",
        "src/planner/pyproject.toml": "",
    }
    specs = project_checks(_repository(tmp_path, files, "driver", "planner"))
    assert [(spec.name, spec.directory) for spec in specs] == [
        ("driver-build", "."),
        ("driver-test", "."),
    ]


def test_broken_files_leave_the_verdict_to_their_own_tool(tmp_path: Path) -> None:
    files = {"src/api/pyproject.toml": "x = [", "src/web/package.json": "[1]"}
    commands = _commands(_repository(tmp_path, files, "api", "web"))
    assert set(commands) == {"api-install", "api-pytest"}


def test_an_app_of_no_known_language_is_named(tmp_path: Path) -> None:
    root = _repository(tmp_path, {"src/cli/go.mod": "", "src/shell/run.sh": ""}, "cli", "shell")
    assert unknown_apps(root) == ["shell"]


def test_names_are_safe_for_files_and_containers(tmp_path: Path) -> None:
    root = _repository(tmp_path, {"src/a/go.mod": ""}, "a")
    manifest = 'apiVersion: openfactory/v1\napps:\n  "My app/ü":\n    path: src/a\n    tests: []\n'
    (root / "openfactory.yaml").write_text(manifest, encoding="utf-8")
    assert next(spec.name for spec in project_checks(root)) == "My-app--install"
