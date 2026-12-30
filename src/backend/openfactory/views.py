"""Role-specific workspace projections built from the layout manifest.

The root ``apps:`` registry decides which paths are source and which are
tests (see ``openfactory.layout``). This module turns that one contract
into each factory role's *view* of the workspace — the exact paths a role
sees, the exact paths its written changes may touch, and the allow/deny
policy the injected bulk filesystem tool enforces, all generated from the
same declared globs so no role can bypass its view through bulk selectors:

- the **implementer** sees the whole workspace *minus* every declared
  ``tests`` path and the tests' tool file — the information barrier: the
  tests are the tester's, so nothing of them is ever in the implementer's
  view, read or write;
- the **tester** sees only the declared test paths and the tests' tool
  file, read-write, with the directories its globs are anchored under
  scaffolded so it can create new tests there, and blind to everything
  else;
- the **orchestrator**, the **implementation reviewer**, the **planner**, and the **plan
  implementation reviewer** read the full repository and never write. The one
  exception is the orchestrator's change to the manifest's test globs, made with
  the factory's own tool, which lets no existing file change sides.
A view is more than a listing. ``project`` materializes it as the
directory the agent sandbox mounts — the workspace itself is never mounted,
so what a view hides does not exist for the agent, whatever its tools can
do. Files that would steer a coding-agent program (`REPO_FILES`) are left out
of every view and never change. ``copy_back`` merges the round's written changes into the workspace,
where the graph judges them against the view; ``workspace_scope`` gives the
factory's bulk file tool the same paths.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .agents.base import AgentRole
from .harnesses import REPO_FILES
from .layout import Layout, glob_matches
from .paths import MANIFEST_NAME, TEST_TOOLS
from .toolchain import declared_tools

# The roles that read the whole repository and never write to it.
READ_ONLY_ROLES = frozenset(
    {
        AgentRole.PLANNER,
        AgentRole.PLAN_REVIEWER,
        AgentRole.ORCHESTRATOR,
        AgentRole.IMPLEMENTATION_REVIEWER,
    }
)

# Characters that turn a path segment into a pattern; a glob's literal
# directory prefix ends at the first of them.
_WILDCARDS = "*?[{"

# Never a role's content: git metadata and the factory's own directory at the
# top, and the shared layout contract. The manifest rides along into every view
# that hides nothing it names; the implementer's does not carry it at all.
_FACTORY_TOP = frozenset({".git", ".git-home", ".openfactory"})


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
    return (
        parts[0] in _FACTORY_TOP or text == MANIFEST_NAME or not REPO_FILES.isdisjoint(parts)
    )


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


def _test_globs(layout: Layout) -> list[str]:
    """Every app's declared test globs, once each, and the tests' tool file."""
    tests = list(dict.fromkeys(glob for app in layout.apps for glob in app.tests))
    tests.append(TEST_TOOLS)
    return tests


def role_view(role: str, layout: Layout) -> RoleView:
    """The role's view generated from a validated ``apps:`` registry.

    The declared test globs — the union of every app's, in declaration
    order — and the tests' tool file decide both narrow views, from the
    same one contract. The tester's bounds *are* those paths. The
    implementer's view is the whole workspace *minus* them:
    the tests are the tester's, so no declared test path is ever in the
    implementer's view — not to read, not to write, not even to name.
    The read-only roles read all.
    """
    tests = _test_globs(layout)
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
    if role in READ_ONLY_ROLES:
        return RoleView(role=role, read_only=True, include=("**",))
    raise ViewError(f"unknown factory role {role!r} (choose from {sorted(AgentRole)})")


def workspace_scope(role: str, layout: Layout) -> dict:
    """The bulk filesystem tool's policy for one role.

    The same allow/deny paths the projection carries, so the tool cannot
    bypass the view it came from, plus the paths no agent may create.
    """
    view = role_view(role, layout)
    protected = [f"{name}/**" for name in _FACTORY_TOP] + [MANIFEST_NAME]
    for name in REPO_FILES:
        protected += [f"**/{name}", f"**/{name}/**"]
    return {"allow": list(view.include), "deny": [*view.deny, *sorted(protected)]}


def all_files(root: Path) -> list[str]:
    """Every file under ``root``, repo-relative, in a deterministic order.

    Git metadata is never content; everything else — including the
    factory's own bundle files — is listed so callers can classify it
    rather than wonder what was skipped.
    """
    files: list[str] = []
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(entry for entry in dirs if entry != ".git")
        # A symlink to a directory is an entry of its own, never descended
        # into: what it points at is listed where it really lives.
        links = [entry for entry in dirs if Path(base, entry).is_symlink()]
        for name in [*names, *links]:
            files.append(str(Path(base, name).relative_to(root)))
    return sorted(files)


def inventory(workspace: Path) -> dict[str, str]:
    """The workspace's content fingerprint: repo-relative path to file hash.

    This is the "before" and "after" of a round's diff. Factory-managed paths
    never count: no agent's change to them ever leaves its view. A symlink
    fingerprints as its target's name and is never followed: the repository
    may point it at anything.
    """
    found: dict[str, str] = {}
    for rel in all_files(workspace):
        if is_factory_path(rel):
            continue
        entry = workspace / rel
        try:
            content = str(entry.readlink()).encode() if entry.is_symlink() else entry.read_bytes()
            found[rel] = hashlib.sha256(content).hexdigest()
        except OSError:
            found[rel] = "(unreadable)"
    return found


def inventory_changes(before: dict[str, str], after: dict[str, str]) -> list[str]:
    """The files one round changed: created, updated, or deleted, sorted.

    A snapshot pair attributes every change to exactly the round that made it,
    which a git-status diff cannot do once two agents have uncommitted work.
    """
    changed = [path for path, digest in after.items() if before.get(path) != digest]
    return sorted([*changed, *(path for path in before if path not in after)])


def _stays_inside(root: Path, path: Path, *, strict: bool = True) -> bool:
    """Whether ``path``, with every symlink resolved, still lies in ``root``.

    ``strict`` also refuses a link that resolves to nothing: a dangling or
    a looping one.

    The repository is untrusted: a link it carries may name any file the
    backend — or the agent's container — can read.
    """
    try:
        return path.resolve(strict=strict).is_relative_to(root.resolve())
    except OSError:
        return False


def projected_paths(root: Path, layout: Layout, role: str) -> list[str]:
    """Every repo-relative file the role's *content* view of ``root`` carries.

    A view carries exactly the files the role's globs name, and never a
    symlink that leads out of the workspace, nor the factory's furniture:
    the manifest, the injected bundle, and the workspace instructions are
    the contract and the machinery around it, not content a role owns.
    The tester's content is its tests alone; the implementer's is the
    whole tree minus every file the declared test globs name — and minus
    the manifest, the one file that names those very globs. What
    ``project`` adds on top (the scaffold directories; the manifest, for
    a view that hides nothing it names) rides alongside the content as
    furniture, never as it.
    """
    root = Path(root)
    view = role_view(role, layout)
    return [
        rel
        for rel in all_files(root)
        if view.owns(rel) is not None
        and not is_factory_path(rel)
        and _stays_inside(root, root / rel)
    ]


# The files a listing names; an agent searches for the others.
_LISTED = 120


def repo_listing(workspace: Path, hidden: tuple[str, ...] = ()) -> str:
    """The repository listing and README shared into an agent's view file.

    ``hidden`` globs remove every matching path from the listing: a role
    that must not see the tests — the implementer, whose view denies
    every declared test glob — must not learn their names here either.
    Factory-injected artifacts (the bundle, the run dossier, git scratch)
    are never listed: they are the machinery around the run, not content.
    """
    files = [
        str(path.relative_to(workspace))
        for path in sorted(workspace.rglob("*"))
        if _is_listed(workspace, path, hidden)
    ]
    more = len(files) - _LISTED
    listing = "\n".join(files[:_LISTED])
    if more > 0:
        listing += f"\n({more} more files are not listed here; search for them)"
    return f"Files:\n{listing}\n\nREADME:\n{_readme(workspace)}".strip()


def _readme(workspace: Path) -> str:
    for name in ("README.md", "README.rst", "README.txt"):
        candidate = workspace / name
        if candidate.is_file() and _stays_inside(workspace, candidate):
            return candidate.read_text(encoding="utf-8", errors="replace")[:4000]
    return ""


def _is_listed(workspace: Path, path: Path, hidden: tuple[str, ...]) -> bool:
    if not path.is_file() or not _stays_inside(workspace, path):
        return False
    rel = str(path.relative_to(workspace))
    # Machinery is not content. The layout manifest is the repository's own
    # file, but only in the views that hide nothing it names.
    if is_factory_path(rel) and (hidden or rel != MANIFEST_NAME):
        return False
    return not any(glob_matches(glob, rel) for glob in hidden)


def tester_listing(workspace: Path, layout: Layout) -> str:
    """The tester's repository listing: the declared test paths alone.

    The same declared globs that bound the tester's view bound this
    listing: every file it names is a test path the tester may touch,
    and nothing else crosses — no source, no README, not even the
    manifest that names the bounds. The scaffold directories its globs
    are anchored under are named alongside, so the tester can create
    new tests where they are declared even where none exist yet. So are
    the tools the project already has: by name and version only, which is
    what a test needs to know of the implementer's file.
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
    tools = declared_tools(workspace)
    if tools:
        parts.append(
            "Tools the project already has:\n"
            + "\n".join(f"- {name} {version}".rstrip() for name, version in tools.items())
        )
    return "\n\n".join(parts)


@dataclass(frozen=True)
class Projection:
    """One materialized role view, ready to mount and to merge back.

    ``content`` records the files the view was built from, which is how
    ``copy_back`` tells a file the role deleted from one it never had.
    ``role`` says which of its changes may cross. ``owns_manifest`` lets the
    role's change to the layout manifest cross: the orchestrator's, made with
    the factory's own tool.
    """

    root: Path
    view: Path
    content: tuple[str, ...]
    role: RoleView
    owns_manifest: bool = False

    def may_return(self, rel: str) -> bool:
        """Whether a change to ``rel`` may cross into the workspace."""
        if is_factory_path(rel):
            return self.owns_manifest and rel == MANIFEST_NAME
        return not self.role.read_only and self.role.owns(rel) is not None


def _copy_entry(source: Path, target: Path) -> None:
    """Copy one file or symlink, never writing *through* an existing link."""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        target.unlink()
    shutil.copy2(source, target, follow_symlinks=False)


def _same_entry(left: Path, right: Path) -> bool:
    """Whether two paths hold the same file content or the same link."""
    if left.is_symlink() or right.is_symlink():
        return left.is_symlink() and right.is_symlink() and left.readlink() == right.readlink()
    return right.is_file() and left.read_bytes() == right.read_bytes()


def project(root: Path, layout: Layout, role: str, target: Path) -> Projection:
    """Materialize the role's view of ``root`` at ``target``.

    The view is a fresh directory holding only the role's content files,
    the empty directories its globs are anchored under (so it can create
    files where they are declared), and — for a view that hides nothing —
    the layout manifest itself, the shared contract that names the view's
    bounds. A view that *does* hide paths the manifest names (the
    implementer's, which hides every declared test glob) must not carry
    it: a contract that names what a role must not see never crosses into
    that role's view. ``target`` must live outside ``root``: a projection
    of a workspace never nests inside the workspace it projects.
    """
    root = Path(root)
    spec = role_view(role, layout)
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
        _copy_entry(root / rel, target / rel)
    for rel in spec.scaffold:
        (target / rel).mkdir(parents=True, exist_ok=True)
    manifest = root / MANIFEST_NAME
    if manifest.is_file() and not manifest.is_symlink() and not spec.deny:
        _copy_entry(manifest, target / MANIFEST_NAME)
    return Projection(
        root=root,
        view=target,
        content=content,
        role=spec,
        owns_manifest=role == AgentRole.ORCHESTRATOR,
    )


def _incoming_changes(projection: Projection) -> tuple[list[str], list[str]]:
    """The view's changed files that may cross, and those the role may not change.

    Raises before any would leave the workspace.
    """
    root = projection.root
    view = projection.view
    incoming: list[str] = []
    refused: list[str] = []
    for rel in all_files(view):
        if _same_entry(view / rel, root / rel):
            continue
        if not projection.may_return(rel):
            # The factory writes its own files into the view.
            if not is_factory_path(rel):
                refused.append(rel)
            continue
        if (view / rel).is_symlink() or not _stays_inside(
            root, (root / rel).parent, strict=False
        ):
            raise ViewError(f"the round's change at {rel} would leave the workspace")
        incoming.append(rel)
    return incoming, refused


def _deleted(projection: Projection) -> list[str]:
    """The files the role had and that are gone, or directories now."""
    return [
        rel
        for rel in projection.content
        for entry in [projection.view / rel]
        if not os.path.lexists(entry) or (entry.is_dir() and not entry.is_symlink())
    ]


def copy_back(projection: Projection) -> list[str]:
    """Merge the round's changes back into the workspace; the ones that were refused.

    This is the one place that holds a role to its view: a change that the role
    may not make never reaches the workspace, and neither do the factory's own
    files (the layout manifest crosses for the role that owns it). A path that
    would leave the workspace raises before anything is applied: a link the
    round created, or a file below a workspace symlink that points outside.
    """
    root = projection.root
    view = projection.view
    incoming, refused = _incoming_changes(projection)
    deleted = _deleted(projection)
    # Deletions first: a round may replace a file with a directory of the
    # same name, or the other way around.
    for rel in deleted:
        if projection.may_return(rel):
            (root / rel).unlink(missing_ok=True)
    for rel in incoming:
        if (root / rel).is_dir():
            for base, _dirs, _names in os.walk(root / rel, topdown=False):
                Path(base).rmdir()  # refuses a directory that still holds files
        _copy_entry(view / rel, root / rel)
    return sorted({*refused, *(rel for rel in deleted if not projection.may_return(rel))})
