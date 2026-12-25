"""Role-specific workspace projections built from the layout manifest.

The root ``apps:`` registry decides which paths are source and which are
tests (see ``openfactory.layout``). This module turns that one contract
into each factory role's *view* of the workspace — the exact paths a role
sees, the exact paths its written changes may touch, and the allow/deny
policy the injected bulk filesystem tool enforces, all generated from the
same declared globs so no role can bypass its view through bulk selectors:

- the **implementer** sees the whole workspace *minus* every declared
  ``tests`` path — the information barrier: the tests are the tester's,
  so no declared test path is ever in the implementer's view, read or
  write;
- the **tester** sees only the declared test paths, read-write inside
  them, with the directories its globs are anchored under scaffolded so
  it can create new tests there, and blind to everything else;
- the **orchestrator**, the **reviewer**, and the **planner** read the full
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

from .agents.base import AgentRole
from .layout import Layout, glob_matches
from .paths import MANIFEST_NAME

# The automation phases are roles in the projection sense: their view of
# the workspace is the workspace itself — checks judge the tree as it is,
# commits record it as it is — so they never get a narrowed projection.
GATE = "gate"
COMMIT = "commit"

# The roles whose view really is the whole workspace: the relay's
# read-only planners, and the automation phases that judge the tree as it
# is. The implementer is deliberately absent — its view is the whole
# workspace minus every declared test path (see `role_view`).
FULL_VIEW_ROLES = frozenset({AgentRole.PLANNER, AgentRole.ORCHESTRATOR, AgentRole.REVIEWER, GATE, COMMIT})
READ_ONLY_ROLES = frozenset({AgentRole.PLANNER, AgentRole.ORCHESTRATOR, AgentRole.REVIEWER})
# Every role the projection machinery knows. A role outside this set has
# no view to build, so asking for one fails loudly instead of quietly
# handing over the full repository.
VIEW_ROLES = FULL_VIEW_ROLES | {AgentRole.IMPLEMENTER, AgentRole.TESTER}

# Characters that turn a path segment into a pattern; a glob's literal
# directory prefix ends at the first of them.
_WILDCARDS = "*?[{"

# Top-level names the factory owns outright: git metadata, the injected
# OpenCode bundle, the state directory. They are never a role's content.
_FACTORY_TOP = frozenset({".git", ".opencode", ".openfactory"})
# Files the factory writes beside the repository's own content. The layout
# manifest rides along into every projected view that hides nothing it
# names — it is the shared contract that names the view's bounds — while
# never counting as a change a role could own. A view that hides what the
# manifest names (the implementer's) does not carry it at all.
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
    from it on top of that: the implementer's barrier, the union of
    every declared test glob. ``scaffold`` lists the literal directories
    that exist in the view even when empty, so a role can create files
    where its globs name them. ``read_only`` roles never write and never
    get the mutation tool at all.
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

        ``None`` means the path is outside the role's view — the role
        neither sees it nor may touch it — because no include glob names
        it or because a deny glob hides it.
        """
        text = str(rel)
        for glob in self.deny:
            if glob_matches(glob, text):
                return None
        for glob in self.include:
            if glob == "**" or glob_matches(glob, text):
                return glob
        return None


def role_view(role: str, layout: Layout) -> RoleView:
    """The role's view generated from a validated ``apps:`` registry.

    The declared test globs — the union of every app's, in declaration
    order — decide both narrow views, from the same one contract. The
    tester's bounds *are* those globs: a workspace that declares no
    tests grants the tester nothing, which is exactly as narrow as it
    sounds. The implementer's view is the whole workspace *minus* them:
    the tests are the tester's, so no declared test path is ever in the
    implementer's view — not to read, not to write, not even to name.
    Every other role keeps the full view: the automation phases judge
    the workspace exactly as it is, and the read-only roles read all.
    """
    tests: list[str] = []
    for app in layout.apps:
        for glob in app.tests:
            if glob not in tests:
                tests.append(glob)
    if role == AgentRole.TESTER:
        scaffold: list[str] = []
        for glob in tests:
            prefix = _scaffold_prefix(glob)
            if prefix and prefix not in scaffold:
                scaffold.append(prefix)
        return RoleView(
            role=role,
            read_only=False,
            include=tuple(tests),
            scaffold=tuple(scaffold),
        )
    if role == AgentRole.IMPLEMENTER:
        return RoleView(
            role=role,
            read_only=False,
            include=("**",),
            deny=tuple(tests),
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

    A full view carries the whole tree. A narrow view carries exactly the
    files the role's globs name, and never the factory's own furniture:
    the manifest, the injected bundle, and the workspace instructions are
    the contract and the machinery around it, not content a role owns.
    The tester's content is its tests alone; the implementer's is the
    whole tree minus every file the declared test globs name — and minus
    the manifest, the one file that names those very globs. What
    ``project`` adds on top (the scaffold directories; the manifest, for
    a view that hides nothing it names) rides alongside the content as
    furniture, never as it.
    """
    view = role_view(role, layout)
    if view.is_full():
        return _all_files(Path(root))
    return [
        rel
        for rel in _all_files(Path(root))
        if view.owns(rel) is not None and not is_factory_path(rel)
    ]


# Paths the repository listing never names. The injected OpenCode bundle
# and the run dossier (`.openfactory/run/`) are machinery, not repository
# content — without this the dossier's accumulating frame files would crowd
# a 120-entry listing until the repository itself disappeared from it. The
# layout manifest is deliberately absent: it is the repository's own file,
# and naming it (never reading it) is allowed for every role.
_LISTING_HIDDEN_TOP = frozenset({".git", ".git-home", ".opencode", ".openfactory"})
_LISTING_HIDDEN_FILES = frozenset({"opencode.json", "opencode.jsonc", "AGENTS.md"})


def repo_listing(workspace: Path, hidden: tuple[str, ...] = ()) -> str:
    """The repository listing and README shared into an agent's view file.

    ``hidden`` globs remove every matching path from the listing: a role
    that must not see the tests — the implementer, whose view denies
    every declared test glob — must not learn their names here either.
    Factory-injected artifacts (the bundle, the run dossier, git scratch)
    are never listed: they are the machinery around the run, not content.
    """
    readme = ""
    for name in ("README.md", "README.rst", "README.txt"):
        candidate = workspace / name
        if candidate.is_file():
            readme = candidate.read_text(encoding="utf-8", errors="replace")[:4000]
            break
    files: list[str] = []
    for path in sorted(workspace.rglob("*")):
        if len(files) >= 120:
            continue
        if not path.is_file():
            continue
        rel = str(path.relative_to(workspace))
        if rel in _LISTING_HIDDEN_FILES or PurePosixPath(rel).parts[0] in _LISTING_HIDDEN_TOP:
            continue
        if any(glob_matches(glob, rel) for glob in hidden):
            continue
        files.append(rel)
    listing = "\n".join(files)
    return f"Files:\n{listing}\n\nREADME:\n{readme}".strip()


def tester_listing(workspace: Path, layout: Layout) -> str:
    """The tester's repository listing: the declared test paths alone.

    The same declared globs that bound the tester's view bound this
    listing: every file it names is a test path the tester may touch,
    and nothing else crosses — no source, no README, not even the
    manifest that names the bounds. The scaffold directories its globs
    are anchored under are named alongside, so the tester can create
    new tests where they are declared even where none exist yet.
    """
    view = role_view(AgentRole.TESTER, layout)
    files = projected_paths(workspace, layout, AgentRole.TESTER)
    listing = "\n".join(files) or "(no test files exist yet — write the first ones)"
    parts = [f"Files:\n{listing}"]
    if view.scaffold:
        parts.append(
            "Scaffolded test directories (create new tests there):\n"
            + "\n".join(f"- {rel}" for rel in view.scaffold)
        )
    return "\n\n".join(parts)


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

    A full view needs no copy — the projection *is* the workspace, so the
    read-only rounds keep their exact behavior and the automation phases
    keep judging the real tree. A narrow view is a fresh directory
    holding only the role's content files, the empty directories its
    globs are anchored under (so it can create files where they are
    declared), and — for a view that hides nothing — the layout manifest
    itself, the shared contract that names the view's bounds. A view
    that *does* hide paths the manifest names (the implementer's, which
    hides every declared test glob) must not carry it: the bounds are not
    content, and a contract that names what a role must not see never
    crosses into that role's view. No file outside the view crosses
    either way. ``target`` must live outside ``root``: a projection of a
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
    if manifest.is_file() and not spec.deny:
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
