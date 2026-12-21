"""Role-specific workspace projections built from the layout manifest.

The root ``apps:`` registry decides which paths are source and which are
tests (see ``openfactory.layout``). This module turns that one contract
into each factory role's *view* of the workspace — the exact paths a role
sees, the exact paths its written changes may touch, and the allow/deny
policy the injected bulk filesystem tool enforces, all generated from the
same declared globs so no role can bypass its view through bulk selectors:

- the **implementer** keeps today's full view — every path, read-write —
  until the information-barrier step narrows it by hiding every declared
  ``tests`` path;
- the **tester** sees only the declared test paths, read-write inside
  them, with the directories its globs are anchored under scaffolded so
  it can create new tests there, and blind to everything else;
- the **drafter**, the **reviewer**, and the **planner** read the full
  repository and never write;
- the automation phases — **gate** and **commit** — are roles too, and
  their view is the full repository, because checks and commits judge the
  workspace exactly as it is.

A view is more than a listing. ``project`` materializes it as a directory
an agent sandbox can mount instead of the workspace; ``copy_back`` merges
the role's written changes into the workspace — only from paths the role
owns, each validated against the manifest, so a role can neither smuggle
a change out of its view nor lose one silently; ``workspace_scope`` hands
``write_bundle`` the same allow/deny paths for the injected
``workspace_bulk_fs`` tool.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .agents.base import DRAFTER, IMPLEMENTER, PLANNER, REVIEWER, TESTER
from .layout import Layout, glob_matches
from .paths import MANIFEST_NAME

# The automation phases are roles in the projection sense: their view of
# the workspace is the workspace itself — checks judge the tree as it is,
# commits record it as it is — so they never get a narrowed projection.
GATE = "gate"
COMMIT = "commit"

# Every role the projection machinery knows. A role outside this set has
# no view to build, so asking for one fails loudly instead of quietly
# handing over the full repository.
FULL_VIEW_ROLES = frozenset({IMPLEMENTER, PLANNER, DRAFTER, REVIEWER, GATE, COMMIT})
READ_ONLY_ROLES = frozenset({PLANNER, DRAFTER, REVIEWER})
VIEW_ROLES = FULL_VIEW_ROLES | {TESTER}

# Characters that turn a path segment into a pattern; a glob's literal
# directory prefix ends at the first of them.
_WILDCARDS = "*?[{"

# Top-level names the factory owns outright: git metadata, the injected
# OpenCode bundle, the state directory. They are never a role's content.
_FACTORY_TOP = frozenset({".git", ".opencode", ".openfactory"})
# Files the factory writes beside the repository's own content. The layout
# manifest rides along into every projected view — it is the shared
# contract that names the view's bounds, and it names no source content —
# while never counting as a change a role could own.
_FACTORY_FILES = frozenset(
    {"opencode.json", "opencode.jsonc", "AGENTS.md", MANIFEST_NAME}
)


class ViewError(RuntimeError):
    """A role acted outside the view the manifest grants it.

    The message names the role and the offending path, so a human can
    tell a rogue round from a manifest that needs another glob.
    """


def is_factory_path(rel: str | Path) -> bool:
    """Whether a repo-relative path is factory-managed, not role content."""
    text = str(rel)
    parts = PurePosixPath(text).parts
    if not parts:
        return True
    return parts[0] in _FACTORY_TOP or text in _FACTORY_FILES


def _scaffold_prefix(glob: str) -> str:
    """The literal directory a test glob is anchored under, if any.

    ``src/backend/tests/**`` is anchored under ``src/backend/tests`` and
    ``src/cli/**/*_test.go`` under ``src/cli``; ``**/x`` is anchored
    nowhere (any depth), so it scaffolds nothing.
    """
    head = glob
    for index, char in enumerate(glob):
        if char in _WILDCARDS:
            head = glob[:index]
            break
    slash = head.rfind("/")
    return head[:slash] if slash != -1 else ""


@dataclass(frozen=True)
class RoleView:
    """One role's view of a workspace, as declared by the manifest.

    ``include`` names every path the view carries — and the only paths
    the role's written changes may touch. ``deny`` names paths hidden
    from it on top of that (empty until the implementer's barrier step).
    ``scaffold`` lists the literal directories that exist in the view
    even when empty, so a role can create files where its globs name
    them. ``read_only`` roles never write and never get the mutation
    tool at all.
    """

    role: str
    read_only: bool
    include: tuple[str, ...]
    deny: tuple[str, ...] = ()
    scaffold: tuple[str, ...] = ()

    def is_full(self) -> bool:
        """Whether the view is the whole workspace, unprojected."""
        return self.include == ("**",) and not self.deny

    def owns(self, rel: str | Path) -> str | None:
        """The first include glob naming ``rel``, or ``None``.

        ``None`` means the path is outside the role's view: the role
        neither sees it nor may touch it.
        """
        text = str(rel)
        for glob in self.include:
            if glob == "**" or glob_matches(glob, text):
                return glob
        return None


def role_view(role: str, layout: Layout) -> RoleView:
    """The role's view generated from a validated ``apps:`` registry.

    The tester's bounds are the union of every app's declared test globs,
    in declaration order; a workspace that declares no tests grants the
    tester nothing, which is exactly as narrow as it sounds. Every other
    role keeps the full view today — the implementer's narrowing is a
    later, deliberate flip, never a side effect of this machinery.
    """
    if role == TESTER:
        include: list[str] = []
        for app in layout.apps:
            for glob in app.tests:
                if glob not in include:
                    include.append(glob)
        scaffold: list[str] = []
        for glob in include:
            prefix = _scaffold_prefix(glob)
            if prefix and prefix not in scaffold:
                scaffold.append(prefix)
        return RoleView(
            role=role,
            read_only=False,
            include=tuple(include),
            scaffold=tuple(scaffold),
        )
    if role in FULL_VIEW_ROLES:
        return RoleView(
            role=role,
            read_only=role in READ_ONLY_ROLES,
            include=("**",),
        )
    raise ViewError(
        f"unknown factory role {role!r} (choose from {sorted(VIEW_ROLES)})"
    )


def workspace_scope(role: str, layout: Layout) -> dict:
    """The bulk filesystem tool's policy for one role.

    The dict is ``write_bundle``'s ``workspace_tool_scope`` shape: the
    same allow/deny paths the projection carries, so the tool cannot
    bypass the view it came from. An empty ``allow`` is meaningful — a
    repo that declares no tests hands the tester nothing to touch — so
    it must survive as an empty list, never widen into a default.
    """
    view = role_view(role, layout)
    return {
        "role": role,
        "read_only": view.read_only,
        "allow": list(view.include),
        "deny": list(view.deny),
    }


def _all_files(root: Path) -> list[str]:
    """Every file under ``root``, repo-relative, in a deterministic order.

    Git metadata is never content; everything else — including the
    factory's own bundle files — is listed so callers can classify it
    rather than wonder what was skipped.
    """
    files: list[str] = []
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(entry for entry in dirs if entry != ".git")
        for name in names:
            files.append(str(Path(base, name).relative_to(root)))
    return sorted(files)


def projected_paths(root: Path, layout: Layout, role: str) -> list[str]:
    """Every repo-relative file the role's *content* view of ``root`` carries.

    A full view carries the whole tree; the tester's carries exactly the
    files its apps' declared globs name — no source file, no repository
    README, nothing but tests. What ``project`` adds on top (the layout
    manifest, the scaffold directories) is the factory's own furniture,
    not the role's content.
    """
    view = role_view(role, layout)
    if view.is_full():
        return _all_files(Path(root))
    return [rel for rel in _all_files(Path(root)) if view.owns(rel) is not None]


@dataclass(frozen=True)
class Projection:
    """One materialized role view, ready to mount and to merge back.

    ``full`` views are the workspace itself — nothing was copied, so
    there is nothing to merge back. A narrow view's ``content`` records
    the files it was built from, which is how ``copy_back`` tells a file
    the role deleted from one the role never had.
    """

    root: Path
    view: Path
    role: str
    spec: RoleView
    full: bool
    content: tuple[str, ...]


def project(root: Path, layout: Layout, role: str, target: Path) -> Projection:
    """Materialize the role's view of ``root`` at ``target``.

    A full view needs no copy — the projection *is* the workspace, so
    today's implementer rounds keep their exact behavior and the
    automation phases keep judging the real tree. A narrow view is a
    fresh directory holding only the role's content files, the empty
    directories its globs are anchored under (so it can create files
    where they are declared), and the layout manifest itself — the
    shared contract that names the view's bounds; no source file ever
    crosses. ``target`` must live outside ``root``: a projection of a
    workspace never nests inside the workspace it projects.
    """
    root = Path(root)
    spec = role_view(role, layout)
    if spec.is_full():
        return Projection(
            root=root, view=root, role=role, spec=spec, full=True, content=()
        )
    target = Path(target)
    root_abs, target_abs = root.absolute(), target.absolute()
    if target_abs == root_abs or root_abs in target_abs.parents:
        raise ViewError(
            f"the {role} projection must live outside the workspace it projects"
        )
    content = tuple(projected_paths(root, layout, role))
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    for rel in content:
        destination = target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / rel, destination)
    for rel in spec.scaffold:
        (target / rel).mkdir(parents=True, exist_ok=True)
    manifest = root / MANIFEST_NAME
    if manifest.is_file():
        shutil.copy2(manifest, target / MANIFEST_NAME)
    return Projection(
        root=root, view=target, role=role, spec=spec, full=False, content=content
    )


@dataclass(frozen=True)
class CopyBack:
    """What one round's written changes did to the workspace."""

    copied: tuple[str, ...] = ()
    deleted: tuple[str, ...] = ()


def copy_back(projection: Projection) -> CopyBack:
    """Merge the role's written changes back into the workspace.

    Every changed path is validated against the view *before* anything is
    applied: only paths the role owns cross back, and a path outside them
    fails loudly with the merge untouched — the round cannot claim success
    while its change is dropped, a role cannot reach through its view into
    someone else's tree, and a rogue path never leaves a half-merged
    workspace behind. Factory-managed files (the injected bundle, the
    manifest) never cross: they are the factory's, not a role's change.
    Full views are the workspace itself, so there is nothing to do.
    """
    if projection.full:
        return CopyBack()
    spec = projection.spec
    root = projection.root
    view_dir = projection.view
    incoming: list[tuple[str, Path, Path]] = []
    for rel in _all_files(view_dir):
        if is_factory_path(rel):
            continue
        if spec.owns(rel) is None:
            raise ViewError(
                f"the {spec.role} view allows only its declared paths; {rel} is "
                "outside them"
            )
        source = view_dir / rel
        target = root / rel
        if not target.is_file() or source.read_bytes() != target.read_bytes():
            incoming.append((rel, source, target))
    copied: list[str] = []
    for rel, source, target in incoming:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append(rel)
    deleted: list[str] = []
    for rel in projection.content:
        if (view_dir / rel).exists():
            continue
        target = root / rel
        if target.is_file():
            target.unlink()
            deleted.append(rel)
    return CopyBack(copied=tuple(copied), deleted=tuple(deleted))
