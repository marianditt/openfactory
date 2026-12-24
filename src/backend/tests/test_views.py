"""Per-role workspace views generated from the layout manifest.

The root ``apps:`` registry (see ``openfactory.layout``) is the one contract
that decides which paths are source and which are tests; ``openfactory.views``
turns it into each factory role's view. These tests pin the bounds the
machinery enforces: what each role sees, what its written changes may touch,
and what the injected bulk filesystem tool may select — all derived from the
same declared globs, so no role can bypass its view through bulk selectors.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openfactory.agents.base import AgentRole
from openfactory.layout import Layout, LayoutError, load_layout, parse_layout
from openfactory.paths import MANIFEST_NAME
from openfactory.views import (
    COMMIT,
    GATE,
    CopyBack,
    ViewError,
    copy_back,
    is_factory_path,
    project,
    projected_paths,
    role_view,
    workspace_scope,
)


def _workspace(tmp_path: Path) -> tuple[Path, Layout]:
    """A conforming demo workspace: one app, a test root, a colocated glob.

    ``src/demo`` owns the source; ``tests/**`` names the separate test root
    and ``src/demo/**/*_test.go`` a colocated convention with no files yet —
    so the tester's scaffold has an empty directory to prove it works.
    """
    root = tmp_path / "repo"
    (root / "src" / "demo").mkdir(parents=True)
    (root / "tests" / "unit").mkdir(parents=True)
    (root / MANIFEST_NAME).write_text(
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  demo:\n"
        "    path: src/demo\n"
        "    tests:\n"
        "      - tests/**\n"
        "      - src/demo/**/*_test.go\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text("the repository readme\n", encoding="utf-8")
    (root / "src" / "demo" / "app.py").write_text("APP = 1\n", encoding="utf-8")
    (root / "src" / "demo" / "util.py").write_text("UTIL = 2\n", encoding="utf-8")
    (root / "tests" / "test_app.py").write_text("from demo.app import APP\n", encoding="utf-8")
    (root / "tests" / "unit" / "test_util.py").write_text(
        "from demo.util import UTIL\n", encoding="utf-8"
    )
    return root, load_layout(root)


def test_every_role_gets_the_view_the_manifest_grants(tmp_path: Path) -> None:
    _root, layout = _workspace(tmp_path)

    tester = role_view(AgentRole.TESTER, layout)
    assert tester.read_only is False
    assert tester.include == ("tests/**", "src/demo/**/*_test.go")
    assert tester.deny == ()
    assert tester.scaffold == ("tests", "src/demo")

    # The implementer's information barrier: the whole workspace minus
    # every declared test path — the same globs that bound the tester.
    implementer = role_view(AgentRole.IMPLEMENTER, layout)
    assert implementer.read_only is False
    assert implementer.include == ("**",)
    assert implementer.deny == ("tests/**", "src/demo/**/*_test.go")
    assert not implementer.is_full()
    assert implementer.owns("tests/test_app.py") is None
    assert implementer.owns("src/demo/new_test.go") is None
    assert implementer.owns("src/demo/app.py") == "**"
    assert implementer.owns("README.md") == "**"

    # The automation phases keep the full view: checks and commits judge
    # the workspace exactly as it is.
    for role in (GATE, COMMIT):
        view = role_view(role, layout)
        assert view.is_full()
        assert view.read_only is False
        assert view.include == ("**",)
        assert view.deny == ()

    for role in (AgentRole.PLANNER, AgentRole.ORCHESTRATOR, AgentRole.REVIEWER):
        view = role_view(role, layout)
        assert view.is_full()
        assert view.read_only is True

    with pytest.raises(ViewError, match="unknown factory role"):
        role_view("intern", layout)


def test_projected_paths_are_exactly_the_declared_ones(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)

    # The tester sees its tests — and nothing else: no source, no readme.
    assert projected_paths(root, layout, AgentRole.TESTER) == [
        "tests/test_app.py",
        "tests/unit/test_util.py",
    ]
    # The colocated glob owns its bounds even though it owns no file yet.
    tester = role_view(AgentRole.TESTER, layout)
    assert tester.owns("src/demo/new_test.go") == "src/demo/**/*_test.go"
    assert tester.owns("src/demo/app.py") is None
    assert tester.owns("README.md") is None

    # The implementer's view carries the whole tree minus the tests: no
    # declared test path crosses, from either declared glob, and the
    # readme stays — the barrier hides tests, not the repo. The manifest
    # crosses neither: it names the very globs the view hides, so the
    # contract itself stays out of the content listing.
    blind = projected_paths(root, layout, AgentRole.IMPLEMENTER)
    assert "README.md" in blind
    assert "src/demo/app.py" in blind
    assert MANIFEST_NAME not in blind
    assert "tests/test_app.py" not in blind
    assert "tests/unit/test_util.py" not in blind


def test_project_materializes_the_tester_view(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    target = tmp_path / "views" / "tester"

    projection = project(root, layout, AgentRole.TESTER, target)

    assert projection.full is False
    assert projection.view == target
    assert projection.content == (
        "tests/test_app.py",
        "tests/unit/test_util.py",
    )
    # Only the tests crossed; the manifest rides along as the contract that
    # names the bounds; the colocated glob's directory exists, empty, so the
    # tester can create files where the manifest declares them.
    assert sorted(str(path.relative_to(target)) for path in target.rglob("*")) == [
        "openfactory.yaml",
        "src",
        "src/demo",
        "tests",
        "tests/test_app.py",
        "tests/unit",
        "tests/unit/test_util.py",
    ]
    assert list((target / "src" / "demo").iterdir()) == []
    # No source file ever crosses.
    assert not (target / "src" / "demo" / "app.py").exists()
    assert not (target / "README.md").exists()


def test_full_views_project_the_workspace_itself(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)

    # The read-only roles keep the unprojected workspace; the implementer
    # no longer does — its view hides the tests, so it materializes.
    for role in (AgentRole.PLANNER, AgentRole.ORCHESTRATOR, AgentRole.REVIEWER):
        projection = project(root, layout, role, tmp_path / "unused")
        assert projection.full is True
        assert projection.view == root
        assert projection.content == ()
        assert copy_back(projection) == CopyBack()


def test_project_materializes_the_implementer_view(tmp_path: Path) -> None:
    """The barrier, materialized: everything but the tests, and no manifest.

    The implementer's projection carries every non-test file and nothing
    else. The layout manifest — which names the very globs the view
    hides — does not cross: a contract that names what a role must not
    see never enters that role's view.
    """
    root, layout = _workspace(tmp_path)
    target = tmp_path / "views" / "implementer"

    projection = project(root, layout, AgentRole.IMPLEMENTER, target)

    assert projection.full is False
    assert projection.view == target
    assert "README.md" in projection.content
    assert "src/demo/app.py" in projection.content
    assert "tests/test_app.py" not in projection.content
    assert "tests/unit/test_util.py" not in projection.content
    assert not (target / "tests").exists()
    assert not (target / MANIFEST_NAME).exists()
    assert not (target / "tests" / "test_app.py").exists()


def test_copy_back_rejects_a_test_path_from_the_implementer(tmp_path: Path) -> None:
    """A test path the round smuggled into its view never crosses back.

    The implementer's own directory could hold a file at a denied path
    (nothing stopped the round from creating one there), but the merge
    validates every changed path against the view *before* applying
    anything — so the whole round is refused and the workspace keeps
    the tester's tests exactly as they were.
    """
    root, layout = _workspace(tmp_path)
    projection = project(root, layout, AgentRole.IMPLEMENTER, tmp_path / "views" / "implementer")

    (projection.view / "src" / "demo" / "app.py").write_text("APP = 2\n", encoding="utf-8")
    smuggled = projection.view / "tests" / "test_app.py"
    smuggled.parent.mkdir(parents=True, exist_ok=True)
    smuggled.write_text("from demo.app import APP  # smuggled\n", encoding="utf-8")

    with pytest.raises(ViewError, match="outside them"):
        copy_back(projection)

    assert (root / "src" / "demo" / "app.py").read_text(encoding="utf-8") == "APP = 1\n"
    assert (root / "tests" / "test_app.py").read_text(encoding="utf-8") == (
        "from demo.app import APP\n"
    )


def test_copy_back_merges_only_owned_changes(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    projection = project(root, layout, AgentRole.TESTER, tmp_path / "views" / "tester")

    # The round's written changes: one file edited, one file added, one
    # file deleted — every one of them at a declared test path.
    (projection.view / "tests" / "test_app.py").write_text(
        "from demo.app import APP  # edited\n", encoding="utf-8"
    )
    (projection.view / "tests" / "unit" / "test_new.py").write_text(
        "NEW = True\n", encoding="utf-8"
    )
    (projection.view / "tests" / "unit" / "test_util.py").unlink()

    merged = copy_back(projection)

    assert sorted(merged.copied) == ["tests/test_app.py", "tests/unit/test_new.py"]
    assert merged.deleted == ("tests/unit/test_util.py",)
    assert (root / "tests" / "test_app.py").read_text(encoding="utf-8").endswith(
        "# edited\n"
    )
    assert (root / "tests" / "unit" / "test_new.py").is_file()
    assert not (root / "tests" / "unit" / "test_util.py").exists()
    # Nothing outside the tests moved.
    assert (root / "src" / "demo" / "app.py").read_text(encoding="utf-8") == "APP = 1\n"


def test_copy_back_fails_closed_on_a_path_outside_the_view(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    projection = project(root, layout, AgentRole.TESTER, tmp_path / "views" / "tester")

    # A change smuggled outside the view — the whole merge is refused, and
    # the legitimate change beside it never lands either: nothing is applied.
    # (The smuggled file hides inside the scaffolded directory the view
    # itself created for the colocated glob.)
    (projection.view / "tests" / "test_app.py").write_text("edited\n", encoding="utf-8")
    smuggled = projection.view / "src" / "demo" / "evil.py"
    smuggled.parent.mkdir(parents=True, exist_ok=True)
    smuggled.write_text("EVIL = 1\n", encoding="utf-8")

    with pytest.raises(ViewError, match="outside them"):
        copy_back(projection)

    assert (root / "tests" / "test_app.py").read_text(encoding="utf-8") == (
        "from demo.app import APP\n"
    )
    assert not (root / "src" / "demo" / "evil.py").exists()


def test_copy_back_never_crosses_factory_files(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    projection = project(root, layout, AgentRole.TESTER, tmp_path / "views" / "tester")

    # The factory's own furniture inside a view — the bundle the next send
    # rewrites, the manifest that names the bounds — is never a role change.
    (projection.view / "opencode.json").write_text('{"tampered": true}\n', encoding="utf-8")
    (projection.view / MANIFEST_NAME).write_text("apps: {}\n", encoding="utf-8")

    merged = copy_back(projection)

    assert merged.copied == ()
    assert merged.deleted == ()
    assert (root / MANIFEST_NAME).read_text(encoding="utf-8").startswith(
        "apiVersion: openfactory/v1\n"
    )
    assert not (root / "opencode.json").exists()


def test_workspace_scope_is_the_view_in_tool_form(tmp_path: Path) -> None:
    _root, layout = _workspace(tmp_path)

    # The tool's bounds are the same declared globs the projection carries.
    assert workspace_scope(AgentRole.TESTER, layout) == {
        "role": AgentRole.TESTER,
        "read_only": False,
        "allow": ["tests/**", "src/demo/**/*_test.go"],
        "deny": [],
    }
    # The implementer's bulk selectors meet the same barrier: the full
    # allow, minus every declared test path.
    assert workspace_scope(AgentRole.IMPLEMENTER, layout) == {
        "role": AgentRole.IMPLEMENTER,
        "read_only": False,
        "allow": ["**"],
        "deny": ["tests/**", "src/demo/**/*_test.go"],
    }
    for role in (AgentRole.PLANNER, AgentRole.ORCHESTRATOR, AgentRole.REVIEWER):
        assert workspace_scope(role, layout)["read_only"] is True


def test_a_view_that_grants_nothing_grants_the_tool_nothing(tmp_path: Path) -> None:
    """An empty allow list is meaningful and must survive as empty.

    A repo that declares no tests hands the tester nothing to touch; a
    repo without the manifest at all declares nothing for anyone. Either
    way the tool's policy stays the narrowest one, never a default wide
    open — only a *missing* policy means "no policy given".
    """
    root, _layout = _workspace(tmp_path)
    (root / MANIFEST_NAME).write_text(
        "apiVersion: openfactory/v1\napps:\n  demo:\n    path: src/demo\n    tests: []\n",
        encoding="utf-8",
    )
    no_tests = load_layout(root)
    assert workspace_scope(AgentRole.TESTER, no_tests)["allow"] == []

    bare = tmp_path / "bare"
    bare.mkdir()
    assert parse_layout(bare) == Layout(apps=())
    assert workspace_scope(AgentRole.TESTER, Layout(apps=()))["allow"] == []


def test_project_refuses_to_nest_inside_the_workspace(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)

    with pytest.raises(ViewError, match="outside the workspace"):
        project(root, layout, AgentRole.TESTER, root / "views" / "tester")


def test_is_factory_path_names_the_factory_owned_paths() -> None:
    assert is_factory_path(".git/HEAD")
    assert is_factory_path(".opencode/plugins/workspace-fs/index.ts")
    assert is_factory_path(".openfactory/state.db")
    assert is_factory_path("opencode.json")
    assert is_factory_path("opencode.jsonc")
    assert is_factory_path("AGENTS.md")
    assert is_factory_path(MANIFEST_NAME)
    assert not is_factory_path("src/demo/app.py")
    assert not is_factory_path("tests/test_app.py")


def test_the_projection_is_rebuilt_from_scratch(tmp_path: Path) -> None:
    """Re-projecting over a stale target never leaks the previous round."""
    root, layout = _workspace(tmp_path)
    target = tmp_path / "views" / "tester"
    target.mkdir(parents=True)
    (target / "stale.txt").write_text("from an earlier round\n", encoding="utf-8")

    projection = project(root, layout, AgentRole.TESTER, target)

    assert not (target / "stale.txt").exists()
    assert projection.content == ("tests/test_app.py", "tests/unit/test_util.py")


def test_parse_layout_reads_the_registry_without_judging_the_tree(
    tmp_path: Path,
) -> None:
    """Mid-run derivations re-read the manifest, never the tree checks.

    ``prepare`` validated the tree before any agent saw it; the views parse
    the registry alone, so a run that is mid-way through changing the tree
    never fails its own scope derivation — but a manifest that is no longer
    well-formed still fails loudly.
    """
    root, layout = _workspace(tmp_path)
    # The tree stops conforming (a source file lands outside every app);
    # parsing — and with it every view — still succeeds.
    (root / "src" / "unmapped.py").write_text("X = 1\n", encoding="utf-8")
    parsed = parse_layout(root)
    assert parsed == layout
    with pytest.raises(LayoutError):
        load_layout(root)
    assert projected_paths(root, parsed, AgentRole.TESTER) == [
        "tests/test_app.py",
        "tests/unit/test_util.py",
    ]

    # A manifest the run itself broke: parsing fails loudly, never silently
    # widens a role's bounds.
    (root / MANIFEST_NAME).write_text("apps: [", encoding="utf-8")
    with pytest.raises(LayoutError):
        parse_layout(root)
