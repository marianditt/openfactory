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
from openfactory.paths import MANIFEST_NAME, SOURCE_TOOLS, TEST_TOOLS
from openfactory.views import (
    ViewError,
    copy_back,
    is_factory_path,
    project,
    projected_paths,
    repo_listing,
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
    assert tester.include == ("tests/**", "src/demo/**/*_test.go", TEST_TOOLS)
    assert tester.deny == ()
    assert tester.scaffold == ("tests", "src/demo")

    # The implementer's information barrier: the whole workspace minus
    # every declared test path — the same globs that bound the tester.
    implementer = role_view(AgentRole.IMPLEMENTER, layout)
    assert implementer.read_only is False
    assert implementer.include == ("**",)
    assert implementer.deny == ("tests/**", "src/demo/**/*_test.go", TEST_TOOLS)
    assert implementer.owns("tests/test_app.py") is None
    assert implementer.owns("src/demo/new_test.go") is None
    assert implementer.owns("src/demo/app.py") == "**"
    assert implementer.owns("README.md") == "**"

    for role in (
        AgentRole.PLANNER,
        AgentRole.PLAN_REVIEWER,
        AgentRole.ORCHESTRATOR,
        AgentRole.IMPLEMENTATION_REVIEWER,
    ):
        view = role_view(role, layout)
        assert view.include == ("**",)
        assert view.deny == ()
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


def test_read_only_views_carry_everything_but_the_factorys_files(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    (root / "AGENTS.md").write_text("the repository's own instructions\n", encoding="utf-8")

    for role in (
        AgentRole.PLANNER,
        AgentRole.PLAN_REVIEWER,
        AgentRole.ORCHESTRATOR,
        AgentRole.IMPLEMENTATION_REVIEWER,
    ):
        projection = project(root, layout, role, tmp_path / "views" / role)
        assert projection.content == (
            "README.md",
            "src/demo/app.py",
            "src/demo/util.py",
            "tests/test_app.py",
            "tests/unit/test_util.py",
        )
        assert (projection.view / MANIFEST_NAME).is_file()
        assert not (projection.view / "AGENTS.md").exists()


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

    assert projection.view == target
    assert "README.md" in projection.content
    assert "src/demo/app.py" in projection.content
    assert "tests/test_app.py" not in projection.content
    assert "tests/unit/test_util.py" not in projection.content
    assert not (target / "tests").exists()
    assert not (target / MANIFEST_NAME).exists()
    assert not (target / "tests" / "test_app.py").exists()


def test_copy_back_merges_the_rounds_changes(tmp_path: Path) -> None:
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

    copy_back(projection)

    assert (root / "tests" / "test_app.py").read_text(encoding="utf-8").endswith(
        "# edited\n"
    )
    assert (root / "tests" / "unit" / "test_new.py").is_file()
    assert not (root / "tests" / "unit" / "test_util.py").exists()
    # Nothing outside the tests moved.
    assert (root / "src" / "demo" / "app.py").read_text(encoding="utf-8") == "APP = 1\n"


def test_only_changes_inside_the_view_return(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    tester = project(root, layout, AgentRole.TESTER, tmp_path / "views" / "tester")
    (tester.view / "src" / "demo" / "evil.py").write_text("EVIL = 1\n", encoding="utf-8")
    (tester.view / "tests" / "test_new.py").write_text("NEW = 1\n", encoding="utf-8")

    assert copy_back(tester) == ["src/demo/evil.py"]
    assert not (root / "src" / "demo" / "evil.py").exists()
    assert (root / "tests" / "test_new.py").is_file()

    # A role that only reads changes and deletes nothing.
    reader = project(root, layout, AgentRole.PLANNER, tmp_path / "views" / "planner")
    (reader.view / "src" / "demo" / "app.py").unlink()
    (reader.view / "notes.md").write_text("Notes\n", encoding="utf-8")
    assert copy_back(reader) == ["notes.md", "src/demo/app.py"]
    assert (root / "src" / "demo" / "app.py").is_file()
    assert not (root / "notes.md").exists()


def test_copy_back_replaces_a_directory_with_a_file_and_back(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    projection = project(root, layout, AgentRole.TESTER, tmp_path / "views" / "tester")
    (projection.view / "tests" / "unit" / "test_util.py").unlink()
    (projection.view / "tests" / "unit").rmdir()
    (projection.view / "tests" / "unit").write_text("now a file\n", encoding="utf-8")
    (projection.view / "tests" / "test_app.py").unlink()
    (projection.view / "tests" / "test_app.py").mkdir()
    (projection.view / "tests" / "test_app.py" / "test_x.py").write_text("X = 1\n", encoding="utf-8")

    copy_back(projection)

    assert (root / "tests" / "unit").read_text(encoding="utf-8") == "now a file\n"
    assert (root / "tests" / "test_app.py" / "test_x.py").is_file()


def test_links_out_of_the_workspace_never_enter_a_view(tmp_path: Path) -> None:
    """The repository is untrusted: its links may name any file on the host.

    Following one would copy the backend's own file into the agent's view;
    recreating it would let the agent read the container's secrets.
    """
    root, layout = _workspace(tmp_path)
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "key").write_text("SECRET", encoding="utf-8")
    (root / "file-link").symlink_to(secret / "key")
    (root / "dir-link").symlink_to(secret)
    (root / "chain").symlink_to("file-link")
    (root / "loop").symlink_to("loop")
    (root / "inner").symlink_to("src/demo/app.py")
    (root / "inner-dir").symlink_to("src")

    projection = project(root, layout, AgentRole.IMPLEMENTATION_REVIEWER, tmp_path / "views" / "implementation_reviewer")

    for name in ("file-link", "dir-link", "chain", "loop"):
        assert name not in projection.content
        assert not (projection.view / name).is_symlink()
        assert not (projection.view / name).exists()
    # Links that stay inside keep working, as links.
    assert (projection.view / "inner").readlink() == Path("src/demo/app.py")
    assert (projection.view / "inner-dir" / "demo" / "app.py").is_file()

    # Nothing the view left out reads as a deletion, and nothing is followed.
    copy_back(projection)
    assert (root / "file-link").is_symlink()
    assert (root / "dir-link").is_symlink()
    assert (root / "inner").is_symlink()


def test_copy_back_never_writes_outside_the_workspace(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "victim").write_text("untouched", encoding="utf-8")
    (root / "dir-link").symlink_to(outside)
    (root / "file-link").symlink_to(outside / "victim")

    # A file where the workspace holds an outside link replaces the link.
    projection = project(root, layout, AgentRole.IMPLEMENTER, tmp_path / "views" / "a")
    (projection.view / "file-link").write_text("mine", encoding="utf-8")
    copy_back(projection)
    assert not (root / "file-link").is_symlink()
    assert (outside / "victim").read_text(encoding="utf-8") == "untouched"

    # A file below an outside directory link is refused, whole round first.
    projection = project(root, layout, AgentRole.IMPLEMENTER, tmp_path / "views" / "b")
    (projection.view / "README.md").write_text("changed", encoding="utf-8")
    (projection.view / "dir-link").mkdir()
    (projection.view / "dir-link" / "planted").write_text("x", encoding="utf-8")
    with pytest.raises(ViewError, match="leave the workspace"):
        copy_back(projection)
    assert not (outside / "planted").exists()
    assert (root / "README.md").read_text(encoding="utf-8") == "the repository readme\n"

    # A link the round itself created is refused.
    projection = project(root, layout, AgentRole.IMPLEMENTER, tmp_path / "views" / "c")
    (projection.view / "planted-link").symlink_to("/etc/passwd")
    with pytest.raises(ViewError, match="leave the workspace"):
        copy_back(projection)


def test_the_listing_never_follows_a_link_out_of_the_workspace(tmp_path: Path) -> None:
    root, _layout = _workspace(tmp_path)
    (tmp_path / "backend.env").write_text("TOKEN=hunter2", encoding="utf-8")
    (root / "README.md").unlink()
    (root / "README.md").symlink_to(tmp_path / "backend.env")

    listing = repo_listing(root)

    assert "hunter2" not in listing
    assert "README.md" not in listing.split("README:")[0]


def test_copy_back_never_crosses_factory_files(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    projection = project(root, layout, AgentRole.TESTER, tmp_path / "views" / "tester")

    # The factory's own furniture inside a view — the bundle the next send
    # rewrites, the manifest that names the bounds — is never a role change.
    (projection.view / "opencode.json").write_text('{"tampered": true}\n', encoding="utf-8")
    (projection.view / MANIFEST_NAME).write_text("apps: {}\n", encoding="utf-8")

    copy_back(projection)

    assert (root / MANIFEST_NAME).read_text(encoding="utf-8").startswith(
        "apiVersion: openfactory/v1\n"
    )
    assert not (root / "opencode.json").exists()


def test_only_the_orchestrators_layout_change_crosses(tmp_path: Path) -> None:
    root, layout = _workspace(tmp_path)
    original = (root / MANIFEST_NAME).read_text(encoding="utf-8")
    changed = original + "# changed\n"
    for role in AgentRole:
        projection = project(root, layout, role, tmp_path / "views" / role)
        (projection.view / MANIFEST_NAME).write_text(changed, encoding="utf-8")
        copy_back(projection)
        owned = role == AgentRole.ORCHESTRATOR
        assert (root / MANIFEST_NAME).read_text(encoding="utf-8") == (
            changed if owned else original
        )
        (root / MANIFEST_NAME).write_text(original, encoding="utf-8")


def test_workspace_scope_is_the_view_in_tool_form(tmp_path: Path) -> None:
    _root, layout = _workspace(tmp_path)

    # Nobody may create git metadata, the factory's files, or a file that would
    # steer a coding-agent program.
    protected = workspace_scope(AgentRole.IMPLEMENTATION_REVIEWER, layout)["deny"]
    assert {".git/**", ".openfactory/**", MANIFEST_NAME, "**/AGENTS.md", "**/.claude/**"} <= set(
        protected
    )
    # The tool's bounds are the same declared globs the projection carries.
    assert workspace_scope(AgentRole.TESTER, layout) == {
        "allow": ["tests/**", "src/demo/**/*_test.go", TEST_TOOLS],
        "deny": protected,
    }
    # The implementer's bulk selectors meet the same barrier: the full
    # allow, minus every declared test path.
    assert workspace_scope(AgentRole.IMPLEMENTER, layout) == {
        "allow": ["**"],
        "deny": ["tests/**", "src/demo/**/*_test.go", TEST_TOOLS, *protected],
    }


def test_without_declared_tests_the_tester_has_only_its_tool_file(tmp_path: Path) -> None:
    """A repo that declares no tests, or has no manifest, never opens wider."""
    root, _layout = _workspace(tmp_path)
    (root / MANIFEST_NAME).write_text(
        "apiVersion: openfactory/v1\napps:\n  demo:\n    path: src/demo\n    tests: []\n",
        encoding="utf-8",
    )
    bare = tmp_path / "bare"
    bare.mkdir()
    for layout in (load_layout(root), parse_layout(bare)):
        assert workspace_scope(AgentRole.TESTER, layout)["allow"] == [TEST_TOOLS]


def test_each_delegate_changes_its_own_tool_file_and_never_sees_the_others(
    tmp_path: Path,
) -> None:
    root, layout = _workspace(tmp_path)
    for name in (SOURCE_TOOLS, TEST_TOOLS):
        (root / name).write_text("[tools]\n", encoding="utf-8")

    for role, own, other in (
        (AgentRole.IMPLEMENTER, SOURCE_TOOLS, TEST_TOOLS),
        (AgentRole.TESTER, TEST_TOOLS, SOURCE_TOOLS),
    ):
        projection = project(root, layout, role, tmp_path / f"view-{role}")
        assert (projection.view / own).is_file()
        assert not (projection.view / other).exists()
        (projection.view / own).write_text(f"# {role}\n", encoding="utf-8")
        copy_back(projection)
        assert (root / own).read_text(encoding="utf-8") == f"# {role}\n"
        assert role_view(role, layout).owns(own)
        assert role_view(role, layout).owns(other) is None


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
