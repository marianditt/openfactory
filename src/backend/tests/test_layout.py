"""The workspace layout contract: the root ``apps:`` registry and its resolver.

The resolver is exercised against scratch trees built per test, plus the
shipped demo fixture — the one layout the whole suite runs against — so
both the contract's rules and the fixture's own declaration are pinned
here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openfactory.layout import (
    AppLayout,
    ClassifiedPath,
    Layout,
    LayoutError,
    _can_claim_under,
    _globs_overlap,
    glob_matches,
    load_layout,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEMO_FIXTURE = REPO_ROOT / "fixtures" / "demo-repo"


def _repo(tmp_path: Path, manifest: str, files: dict[str, str]) -> Path:
    """A scratch workspace: the manifest plus the named files."""
    root = tmp_path / "repo"
    root.mkdir(parents=True)
    (root / "openfactory.yaml").write_text(manifest, encoding="utf-8")
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    return root


_DEMO_MANIFEST = """\
apiVersion: openfactory/v1
apps:
  demo:
    path: src/demo
    tests:
      - tests/**
"""

_PY_APP = "def run() -> None:\n    return None\n"


def _classified(layout: Layout, path: str) -> ClassifiedPath | None:
    return layout.classify(path)


# ── the shipped fixture ────────────────────────────────────────────────────


def test_demo_fixture_conforms_and_classifies() -> None:
    """The fixture the suite runs against satisfies its own declaration."""
    layout = load_layout(DEMO_FIXTURE)

    assert [app.name for app in layout.apps] == ["demo"]
    demo = layout.app("demo")
    assert demo is not None
    assert demo.path == "src/demo"
    assert demo.tests == ("tests/**",)

    assert _classified(layout, "src/demo/greeting.py") == ClassifiedPath(
        kind="source", app="demo"
    )
    assert _classified(layout, "tests/test_greeting.py") == ClassifiedPath(
        kind="test", app="demo"
    )
    # Repo-level files — README, packaging, the manifest itself — are no
    # app's source or test; the contract governs the source root and the
    # declared globs, nothing else.
    assert _classified(layout, "README.md") is None
    assert _classified(layout, "pyproject.toml") is None
    assert _classified(layout, "openfactory.yaml") is None


# ── no contract at all ─────────────────────────────────────────────────────


def test_a_workspace_without_a_manifest_is_no_contract(tmp_path: Path) -> None:
    """Nothing declared, nothing validated — legacy repos are unaffected."""
    root = tmp_path / "plain"
    root.mkdir()
    (root / "src").mkdir()
    (root / "src" / "stray.py").write_text(_PY_APP, encoding="utf-8")

    layout = load_layout(root)

    assert layout.apps == ()
    assert _classified(layout, "src/stray.py") is None


def test_a_foreign_manifest_is_left_alone(tmp_path: Path) -> None:
    """Another tool's openfactory.yaml is never guessed into the registry."""
    root = tmp_path / "foreign"
    root.mkdir()
    (root / "openfactory.yaml").write_text(
        "apiVersion: some.tool/v3\nroot: .\n", encoding="utf-8"
    )

    assert load_layout(root).apps == ()


def test_a_non_mapping_manifest_is_left_alone(tmp_path: Path) -> None:
    root = tmp_path / "listy"
    root.mkdir()
    (root / "openfactory.yaml").write_text("- one\n- two\n", encoding="utf-8")

    assert load_layout(root).apps == ()


def test_an_empty_registry_validates_nothing(tmp_path: Path) -> None:
    """The contract adopted with no apps declared governs no path."""
    root = _repo(tmp_path, "apiVersion: openfactory/v1\napps: {}\n", {})
    assert load_layout(root).apps == ()


# ── a missing app fails with its path and glob ─────────────────────────────


def test_a_missing_app_fails_with_the_app_path_and_glob(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _DEMO_MANIFEST
        + "  ghost:\n    path: src/ghost\n    tests:\n      - tests/**\n",
        {"src/demo/app.py": _PY_APP},
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "'ghost'" in message
    assert "'src/ghost'" in message
    assert "does not exist in the workspace" in message
    assert "'tests/**'" in message


def test_an_app_path_that_is_a_file_fails(tmp_path: Path) -> None:
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n  demo:\n    path: src/demo\n    tests:\n      - tests/**\n"
    )
    root = _repo(tmp_path, manifest, {"src/demo": _PY_APP})

    with pytest.raises(LayoutError, match="is not a directory"):
        load_layout(root)


def test_an_app_path_outside_the_source_root_fails(tmp_path: Path) -> None:
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n  demo:\n    path: apps/demo\n    tests:\n      - tests/**\n"
    )
    root = _repo(tmp_path, manifest, {"apps/demo/app.py": _PY_APP})

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    assert "apps/demo" in str(raised.value)
    assert "source root" in str(raised.value)


# ── overlapping declarations fail ──────────────────────────────────────────


def test_nested_app_paths_fail(tmp_path: Path) -> None:
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  outer:\n    path: src/outer\n    tests:\n      - tests/outer/**\n"
        "  inner:\n    path: src/outer/inner\n    tests:\n      - tests/inner/**\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {"src/outer/app.py": _PY_APP, "src/outer/inner/app.py": _PY_APP},
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "src/outer" in message
    assert "src/outer/inner" in message
    assert "exactly one app" in message


def test_equal_app_paths_fail(tmp_path: Path) -> None:
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/shared\n    tests:\n      - tests/one/**\n"
        "  two:\n    path: src/shared\n    tests:\n      - tests/two/**\n"
    )
    root = _repo(tmp_path, manifest, {"src/shared/app.py": _PY_APP})

    with pytest.raises(LayoutError, match="overlapping paths"):
        load_layout(root)


def test_a_glob_claiming_another_apps_source_fails(tmp_path: Path) -> None:
    """Pointing a test glob into another app's tree claims its source."""
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/one\n    tests:\n      - src/two/**\n"
        "  two:\n    path: src/two\n    tests:\n      - tests/two/**\n"
    )
    root = _repo(
        tmp_path, manifest, {"src/one/app.py": _PY_APP, "src/two/app.py": _PY_APP}
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "'src/two/**'" in message
    assert "src/one" in message
    assert "src/two" in message
    assert "its own app's path" in message


def test_overlapping_test_globs_fail_statically(tmp_path: Path) -> None:
    """Two apps claiming one glob fail even before any such file exists."""
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/one\n    tests:\n      - tests/**\n"
        "  two:\n    path: src/two\n    tests:\n      - tests/**\n"
    )
    root = _repo(
        tmp_path, manifest, {"src/one/app.py": _PY_APP, "src/two/app.py": _PY_APP}
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "'tests/**'" in message
    assert "src/one" in message
    assert "src/two" in message


def test_contained_test_roots_still_overlap(tmp_path: Path) -> None:
    """`tests/**` swallows `tests/unit/**`: containment is overlap too."""
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/one\n    tests:\n      - tests/**\n"
        "  two:\n    path: src/two\n    tests:\n      - tests/unit/**\n"
    )
    root = _repo(
        tmp_path, manifest, {"src/one/app.py": _PY_APP, "src/two/app.py": _PY_APP}
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "'tests/**'" in message
    assert "'tests/unit/**'" in message
    assert "src/one" in message
    assert "src/two" in message


def test_an_exact_deep_glob_claiming_source_fails_on_the_file(
    tmp_path: Path,
) -> None:
    """An exact-file glob inside another app's tree fails on the real file."""
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/one\n    tests:\n      - src/two/deep/x_test.py\n"
        "  two:\n    path: src/two\n    tests:\n      - tests/two/**\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {
            "src/one/app.py": _PY_APP,
            "src/two/deep/x_test.py": _PY_APP,
            "src/two/app.py": _PY_APP,
        },
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "src/two/deep/x_test.py" in message
    assert "src/one" in message
    assert "src/two" in message


def test_two_separate_test_roots_coexist(tmp_path: Path) -> None:
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/one\n    tests:\n      - tests/unit/**\n"
        "  two:\n    path: src/two\n    tests:\n      - tests/integration/**\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {
            "src/one/app.py": _PY_APP,
            "src/two/app.py": _PY_APP,
            "tests/unit/test_one.py": _PY_APP,
            "tests/integration/test_two.py": _PY_APP,
        },
    )

    layout = load_layout(root)

    assert _classified(layout, "tests/unit/test_one.py") == ClassifiedPath(
        kind="test", app="one"
    )
    assert _classified(layout, "tests/integration/test_two.py") == ClassifiedPath(
        kind="test", app="two"
    )


def test_one_file_claimed_by_two_apps_fails(tmp_path: Path) -> None:
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/one\n    tests:\n      - tests/unit/*.py\n"
        "  two:\n    path: src/two\n    tests:\n      - tests/unit/test_shared.py\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {
            "src/one/app.py": _PY_APP,
            "src/two/app.py": _PY_APP,
            "tests/unit/test_shared.py": _PY_APP,
        },
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "tests/unit/test_shared.py" in message
    assert "src/one" in message
    assert "src/two" in message


def test_a_real_file_claimed_by_two_apps_fails_even_where_globs_look_distinct(
    tmp_path: Path,
) -> None:
    """The exact matcher is the final authority, file by file.

    Character-class globs can share a file while their literal affixes look
    distinct, so the static overlap pass may not see the pair — but the
    workspace walk classifies the real file against both and fails on it,
    whichever layer speaks first.
    """
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  one:\n    path: src/one\n    tests:\n      - docs/x[ab].py\n"
        "  two:\n    path: src/two\n    tests:\n      - docs/x[ac].py\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {
            "src/one/app.py": _PY_APP,
            "src/two/app.py": _PY_APP,
            "docs/xa.py": _PY_APP,
        },
    )

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "docs/x" in message
    assert "src/one" in message
    assert "src/two" in message
    assert "exactly one app" in message


# ── the globs encode the toolchain's convention ────────────────────────────


def test_colocated_go_style_tests_classify_as_tests(tmp_path: Path) -> None:
    """A glob inside the app's own path: colocated tests, no separate root."""
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  cli:\n"
        "    path: src/cli\n"
        "    tests:\n"
        "      - src/cli/**/*_test.go\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {
            "src/cli/main.go": "package main\n",
            "src/cli/main_test.go": "package main\n",
            "src/cli/internal/tool_test.go": "package internal\n",
        },
    )

    layout = load_layout(root)

    assert _classified(layout, "src/cli/main.go") == ClassifiedPath(
        kind="source", app="cli"
    )
    assert _classified(layout, "src/cli/main_test.go") == ClassifiedPath(
        kind="test", app="cli"
    )
    assert _classified(layout, "src/cli/internal/tool_test.go") == ClassifiedPath(
        kind="test", app="cli"
    )


def test_brace_expanded_globs_match_each_alternate(tmp_path: Path) -> None:
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  web:\n"
        "    path: src/web\n"
        "    tests:\n"
        "      - src/web/src/**/*.test.{ts,tsx}\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {
            "src/web/src/App.tsx": "export default function App() {}\n",
            "src/web/src/App.test.tsx": "export default function t() {}\n",
            "src/web/src/lib/util.ts": "export const id = 1;\n",
            "src/web/src/lib/util.test.ts": "export const t = 1;\n",
        },
    )

    layout = load_layout(root)

    assert _classified(layout, "src/web/src/App.tsx") == ClassifiedPath(
        kind="source", app="web"
    )
    assert _classified(layout, "src/web/src/App.test.tsx") == ClassifiedPath(
        kind="test", app="web"
    )
    assert _classified(layout, "src/web/src/lib/util.ts") == ClassifiedPath(
        kind="source", app="web"
    )
    assert _classified(layout, "src/web/src/lib/util.test.ts") == ClassifiedPath(
        kind="test", app="web"
    )


def test_a_glob_that_matches_nothing_yet_is_valid(tmp_path: Path) -> None:
    """An app may declare tests before they exist; the tester writes them."""
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  fresh:\n"
        "    path: src/fresh\n"
        "    tests:\n"
        "      - tests/fresh/**\n"
    )
    root = _repo(tmp_path, manifest, {"src/fresh/app.py": _PY_APP})

    layout = load_layout(root)

    assert layout.app("fresh") is not None
    assert _classified(layout, "tests/fresh/not_there_yet.py") == ClassifiedPath(
        kind="test", app="fresh"
    )


def test_a_root_level_glob_never_crosses_into_the_source_root(
    tmp_path: Path,
) -> None:
    """`*` stays within one segment: `*_test.go` names root files only."""
    manifest = (
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  cli:\n"
        "    path: src/cli\n"
        "    tests:\n"
        "      - '*_test.go'\n"
    )
    root = _repo(
        tmp_path,
        manifest,
        {
            "src/cli/main.go": "package main\n",
            "src/cli/main_test.go": "package main\n",
            "root_test.go": "package main\n",
        },
    )

    layout = load_layout(root)

    assert _classified(layout, "root_test.go") == ClassifiedPath(
        kind="test", app="cli"
    )
    assert _classified(layout, "src/cli/main_test.go") == ClassifiedPath(
        kind="source", app="cli"
    )


# ── unmapped paths under the source root fail ─────────────────────────────


def test_an_unmapped_source_path_fails(tmp_path: Path) -> None:
    """A path under src/ that no app maps — source or test — fails, named."""
    root = tmp_path / "stray"
    root.mkdir()
    (root / "openfactory.yaml").write_text(_DEMO_MANIFEST, encoding="utf-8")
    (root / "src" / "demo").mkdir(parents=True)
    (root / "src" / "demo" / "app.py").write_text(_PY_APP, encoding="utf-8")
    (root / "src" / "orphan").mkdir(parents=True)
    (root / "src" / "orphan" / "thing.py").write_text(_PY_APP, encoding="utf-8")

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "src/orphan/thing.py" in message
    assert "src/demo" in message
    assert "source root" in message


def test_unmapped_listing_folds_many_offenders(tmp_path: Path) -> None:
    root = tmp_path / "many"
    root.mkdir()
    (root / "openfactory.yaml").write_text(_DEMO_MANIFEST, encoding="utf-8")
    (root / "src" / "demo").mkdir(parents=True)
    (root / "src" / "demo" / "app.py").write_text(_PY_APP, encoding="utf-8")
    for index in range(12):
        orphan = root / "src" / f"orphan{index}"
        orphan.mkdir(parents=True)
        (orphan / "thing.py").write_text(_PY_APP, encoding="utf-8")

    with pytest.raises(LayoutError) as raised:
        load_layout(root)

    message = str(raised.value)
    assert "src/orphan0/thing.py" in message
    assert "and 2 more" in message


def test_repo_level_files_never_count_as_unmapped(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        _DEMO_MANIFEST,
        {
            "src/demo/app.py": _PY_APP,
            "README.md": "# demo\n",
            "docs/guide.md": "# guide\n",
            ".gitignore": "__pycache__/\n",
        },
    )

    layout = load_layout(root)

    assert _classified(layout, "docs/guide.md") is None
    assert _classified(layout, ".gitignore") is None


# ── malformed declarations fail loudly ─────────────────────────────────────


@pytest.mark.parametrize(
    ("manifest", "match"),
    [
        (
            "apiVersion: openfactory/v1\napps:\n  demo: src/demo\n",
            "mapping of 'path' and 'tests'",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n    tests:\n"
            "      - tests/**\n",
            "declares no 'path'",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n    path: src/demo\n",
            "declares no 'tests'",
        ),
        (
            "apiVersion: openfactory/v1\n"
            "apps:\n  demo:\n    path: src/demo\n    language: go\n"
            "    tests:\n      - tests/**\n",
            "no language field",
        ),
        (
            "apiVersion: openfactory/v1\napps: []\n",
            "must be a mapping",
        ),
        (
            "apiVersion: openfactory/v2\napps:\n  demo:\n    path: src/demo\n"
            "    tests:\n      - tests/**\n",
            "expected 'openfactory/v1'",
        ),
        (
            "apiVersion: openfactory/v1\nproject: demo\n"
            "apps:\n  demo:\n    path: src/demo\n    tests:\n      - tests/**\n",
            "unknown key",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: src/demo\n    tests:\n      - ''\n",
            "empty test glob",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: src/demo\n    tests:\n      - tests/**/\n",
            "name files, not directories",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: src/demo\n    tests:\n      - /etc/**\n",
            "repo-relative",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: src/demo\n    tests:\n      - ../outside/**\n",
            "escapes the repository",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: src/**\n    tests:\n      - tests/**\n",
            "literal directory",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: ../away\n    tests:\n      - tests/**\n",
            "escapes the repository",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: src/demo\n    tests:\n      - 'tests/{one'\n",
            "without a matching '}'",
        ),
        (
            "apiVersion: openfactory/v1\napps:\n  demo:\n"
            "    path: src/demo\n    tests:\n      - tests/**\n      - 7\n",
            "non-string test glob",
        ),
    ],
)
def test_malformed_declarations_fail_loudly(
    tmp_path: Path, manifest: str, match: str
) -> None:
    root = _repo(tmp_path, manifest, {"src/demo/app.py": _PY_APP})

    with pytest.raises(LayoutError, match=match):
        load_layout(root)


# ── classification is a query, tolerant of unusable input ─────────────────


def test_classify_rejects_unusable_paths() -> None:
    layout = Layout(apps=())

    assert layout.classify("") is None
    assert layout.classify("/absolute/path.py") is None
    assert layout.classify("../escape.py") is None
    assert layout.classify(Path("relative.py")) is None


def test_classify_prefers_a_test_glob_over_the_app_path() -> None:
    """A colocated test inside its app's tree is a test, not source."""
    layout = Layout(
        apps=(
            AppLayout(
                name="app",
                path="src/app",
                tests=("src/app/**/*_test.go",),
            ),
        )
    )

    assert _classified(layout, "src/app/code.go") == ClassifiedPath(
        kind="source", app="app"
    )
    assert _classified(layout, "src/app/code_test.go") == ClassifiedPath(
        kind="test", app="app"
    )


def test_globs_mean_what_the_orchestrators_tool_reads() -> None:
    """The tool that changes the globs is written in Go and runs the same table."""
    path = REPO_ROOT / "docker" / "agent" / "tools" / "testdata" / "globs.json"
    table = json.loads(path.read_text(encoding="utf-8"))
    checks = {"matches": glob_matches, "overlaps": _globs_overlap, "reaches": _can_claim_under}
    assert set(table) == set(checks)
    for kind, check in checks.items():
        for one, two, expected in table[kind]:
            assert check(one, two) is expected, (kind, one, two)
