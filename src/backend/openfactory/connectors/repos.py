"""Repository providers: where code comes from and where commits go.

`DirectoryRepoProvider` is a reusable base for local or custom forges: it copies
a working tree into the job workspace and keeps a normal git history without
publishing pull requests. The GitHub provider keeps a backend-owned bare mirror
and a credential-free workspace: the token is only used by backend git/API calls
and is never written into the job checkout or passed to the sandbox.
"""

from __future__ import annotations

import asyncio
import re
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from ..config import Settings
from .github import (
    GitHubClient,
    GitHubError,
    IssueSummary,
    PullRequest,
    RepoRef,
    git_auth_args,
    issue_number,
    parse_repo_ref,
)

GIT_IDENTITY = (
    "-c",
    "user.name=OpenFactory",
    "-c",
    "user.email=openfactory@localhost",
)

# The run dossier (`.openfactory/run/`, ADR 0033) is factory machinery
# inside the workspace: the git exclude keeps `git add -A` from ever
# staging it. The injected agent bundle needs no such line: it is written
# into the role's view and never into the workspace.
_EXCLUDE_LINES = (
    ".git-home/\n"
    ".openfactory/\n"
)

# The message `rebase` stamps on the stash that holds a run's uncommitted
# work while its branch is being moved. Finding that message again later is
# what makes a half-finished move resumable after a backend restart.
_SNAPSHOT_MESSAGE = "openfactory: snapshot before rebase"


class GitError(RuntimeError):
    pass


def _display(args: tuple[str, ...]) -> str:
    return " ".join(
        "<redacted>" if arg.startswith("http.extraHeader=") else arg for arg in args
    )


@dataclass
class _GitOptions:
    """The keyword options of `_git`."""

    home: Path | None = None
    token: str | None = None
    git_dir: Path | None = None
    work_tree: Path | None = None


async def _git(cwd: Path, *args: str, **options) -> str:
    """Run git in `cwd`; keyword options are `_GitOptions`'s fields."""
    chosen = _GitOptions(**options)
    git_dir = chosen.git_dir
    home = chosen.home or (cwd / ".git-home")
    home.mkdir(parents=True, exist_ok=True)
    auth = git_auth_args(chosen.token)
    # Address repos explicitly when the git dir lives outside the work tree:
    # nothing inside the (agent-owned) work tree can then redirect git — not a
    # rewritten `.git` pointer, config, or hooks.
    scope: tuple[str, ...] = ()
    if git_dir is not None:
        scope = ("--git-dir", str(git_dir), "--work-tree", str(chosen.work_tree or cwd))
    process = await asyncio.create_subprocess_exec(
        "git",
        *scope,
        *GIT_IDENTITY,
        # The sandbox chowns each workspace to the agent uid so the agent can
        # edit it; git running as the backend user then sees a repo owned by
        # someone else and refuses to touch it. The backend created these
        # workspaces itself, so declare them safe per invocation.
        "-c",
        f"safe.directory={git_dir or cwd}",
        *auth,
        *args,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(home),
            "GIT_TERMINAL_PROMPT": "0",
        },
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise GitError(
            f"git {_display(args)} failed ({process.returncode}): "
            f"{stderr.decode(errors='replace').strip()}"
        )
    return stdout.decode(errors="replace").strip()


def _slug(value: str, limit: int = 48) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    return (cleaned or "task")[:limit]


def _split_nul(raw: str) -> list[str]:
    """Split NUL-separated git output (`-z`) into paths, tolerating padding."""
    return [part for part in raw.split("\x00") if part]


def _format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{size} B"


# How many offending paths a guard rejection lists before folding the rest
# into a count; the point is to point a human at the damage, not to mirror
# the whole tree into an error message.
_GUARD_LISTING_LIMIT = 25


def guard_staged_commit(
    workspace: Path, staged: list[str], settings: Settings
) -> None:
    """Reject a commit that would sweep an unreasonable amount of data.

    The gate runs on a throwaway copy, so what reaches the commit is what the
    implementing agent itself left behind. `git add -A` stages all of it — this
    guard refuses the commit when the staged set exceeds the configured limits
    (file count, single-file size, total size), listing the offenders. Loud
    by design and never silently dropping or excluding anything: the commit
    simply does not happen.
    """
    largest = _staged_sizes(workspace, staged)
    total = sum(size for size, _ in largest)
    per_file = settings.commit_max_file_bytes
    oversized = [entry for entry in largest if per_file and entry[0] > per_file]
    checked = (
        _count_reason(len(staged), settings.commit_max_files),
        _total_reason(total, settings.commit_max_total_bytes),
        _oversized_reason(len(oversized), per_file),
    )
    reasons = [reason for reason in checked if reason]
    if reasons:
        raise _guard_error(reasons, oversized or largest)


def _count_reason(count: int, limit: int) -> str | None:
    if limit and count > limit:
        return f"{count} staged files exceed the limit of {limit}"
    return None


def _total_reason(total: int, limit: int) -> str | None:
    if limit and total > limit:
        return (
            f"the staged change totals {_format_bytes(total)}, over the "
            f"{_format_bytes(limit)} limit"
        )
    return None


def _oversized_reason(count: int, limit: int) -> str | None:
    if count:
        return f"{count} file(s) exceed the {_format_bytes(limit)} single-file limit"
    return None


def _staged_sizes(workspace: Path, staged: list[str]) -> list[tuple[int, str]]:
    sizes: list[tuple[int, str]] = []
    for path in staged:
        try:
            # lstat: a staged symlink commits its target path, not the
            # target's content, so the link's own size is the honest number.
            sizes.append(((workspace / path).lstat().st_size, path))
        except OSError:
            # A staged deletion has no file to size; it counts, weighs nothing.
            continue
    return sizes


def _guard_error(reasons: list[str], offenders: list[tuple[int, str]]) -> GitError:
    offenders.sort(reverse=True)
    listing = "\n".join(
        f"- {_format_bytes(size)}  {path}" for size, path in offenders[:_GUARD_LISTING_LIMIT]
    )
    if len(offenders) > _GUARD_LISTING_LIMIT:
        listing += f"\n- … and {len(offenders) - _GUARD_LISTING_LIMIT} more"
    return GitError(
        "the pre-commit guard rejected this change:\n"
        + "\n".join(f"- {reason}" for reason in reasons)
        + "\nlargest staged files:\n"
        + listing
        + "\nnothing was committed; clean up the workspace and retry"
    )


def _marked_files(conflicts: list[str]) -> str:
    """The conflicted paths as a report list, or nothing when there are none.

    Reports name the files to resolve themselves — git's own conflict lines
    are not reliable for that, since whether they reach the captured error
    stream depends on the git version.
    """
    if not conflicts:
        return ""
    return "\n" + "\n".join(f"- {path}" for path in conflicts)


def _has_leftover_markers(text: str) -> bool:
    """Whether `text` still carries a whole unresolved conflict hunk.

    Git writes conflicts as `<<<<<<< label` … `=======` … `>>>>>>> label` at
    line starts, so only that complete structure counts: ordinary text — a
    Markdown `=======` underline, a lone arrow — never reads as unresolved.
    """
    opened = False
    split = False
    for raw in text.splitlines():
        line = raw.rstrip()
        if line.startswith("<<<<<<<"):
            opened, split = True, False
        elif opened and line.startswith("|||||||"):
            # The diff3 style inserts the common base between the two sides.
            continue
        elif opened and line == "=======":
            split = True
        elif split and line.startswith(">>>>>>>"):
            return True
    return False


def _commit_args(message: str, amend: bool) -> list[str]:
    amending = ["--amend"] if amend else []
    return ["commit", "--quiet", *amending, "--allow-empty", "-m", message]


def _stopped_report(base: str, conflicts: list[str], exc: GitError, stashed: bool) -> str:
    report = (
        f"the rebase onto origin/{base} stopped with conflicts; resolve "
        f"the marked files in the workspace to continue it:"
        f"{_marked_files(conflicts)}\n{exc}"
    )
    if stashed:
        report += (
            "\nthe uncommitted work snapshot taken before the rebase is "
            "kept aside and is restored once the rebase continues"
        )
    return report


@dataclass
class RebaseResult:
    """What happened when a rebase onto the latest selected base was started.

    ``status`` is one of:

    - ``complete`` — the branch now sits on the latest base. Committed work
      was replayed onto it and the workspace kept its exact committed-versus-
      dirty shape; no temporary commit was left behind.
    - ``conflict`` — the move stopped. The workspace files carry both sides
      of every conflict (so they can be resolved there by editing files
      alone) and ``conflicts`` / ``output`` report the paths and git's own
      message; ``continue_rebase`` finishes the move from those edits.
    - ``noop`` — the provider has no upstream, so there is nothing to rebase
      onto.

    ``base_branch`` and ``base_sha`` name the base that was rebased onto and
    its refreshed tip. ``head_sha`` is the run branch's head: where it moved
    to when the rebase completed, or where it still sits when a conflict
    stopped the move. ``conflicts``/``output`` carry the conflicted paths and
    git's own report.
    """

    status: Literal["complete", "conflict", "noop"]
    base_branch: str | None = None
    base_sha: str | None = None
    head_sha: str | None = None
    conflicts: list[str] = field(default_factory=list)
    output: str = ""


class RepoProvider(Protocol):
    name: str
    supports_pull_requests: bool
    # Whether the cockpit's issue picker can list this repository's issues.
    supports_issue_listing: bool

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        """Create a clean checkout in `workspace`; return the base commit sha."""

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        """Start a rebase onto the latest selected base, keeping all work.

        Committed work is replayed; staged, unstaged, and untracked work is
        preserved exactly. A conflict is reported in the result — never raised
        and never discarded — with the workspace left resolvable.
        """

    async def continue_rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        """Finish a stopped move from the implementer's workspace edits.

        The implementer resolved the reported conflicts by editing files
        alone — no Git, no credentials, no `.git`. This validates the
        resolutions (a conflicted path must be gone or carry no whole
        conflict hunk anymore), stages the additions, modifications, and
        deletions on their behalf, and continues the stopped rebase or the
        pending uncommitted-work restoration without an editor. Another
        conflict is returned — never raised — while work is still needed;
        completion restores the uncommitted work taken aside before the
        move, leaves no temporary state behind, and reports the new base
        and rewritten head.
        """

    async def commit(
        self, workspace: Path, message: str, *, amend: bool = False
    ) -> tuple[str, str]:
        """Stage everything and commit (or amend HEAD); return `(branch, sha)`."""

    async def diff(self, workspace: Path, base_sha: str | None = None) -> tuple[str, list[str]]:
        """Return `(unified diff, changed file paths)` for the whole run."""

    async def root_files(self, repo_ref: str | None, names: tuple[str, ...]) -> dict[str, str]:
        """Those of the named files that the base branch has at its root."""

    async def has_uncommitted_changes(self, workspace: Path) -> bool:
        """Whether the workspace has uncommitted/staged/untracked changes."""

    async def issue_content(self, repo_ref: str | None, issue: str | None) -> str:
        """The selected issue's full text — the prompt for an issue-driven run.

        Failures are raised, never swallowed: the content *is* the run's
        prompt, so a repository that cannot resolve the reference must fail
        the run instead of silently downgrading it to the short task label.
        """

    async def list_open_issues(self, repo_ref: str | None) -> list[IssueSummary]:
        """The repository's open issues, for the dispatch picker."""

    async def publish(
        self,
        workspace: Path,
        *,
        repo_ref: str | None,
        title: str,
        body: str,
    ) -> PullRequest | None:
        """Push the branch and open a pull request, if the provider supports it."""

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str
    ) -> str:
        """Merge a pull request; return the merge commit sha."""

    async def close_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        """Close a pull request without merging; return the updated pull request."""

    async def sync_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        """Read the current state of a pull request from the provider."""


class DirectoryRepoProvider:
    """Copy a local working tree into the workspace and track changes with git.

    This is the base for custom/self-hosted forges and for the test factory. It
    does not publish pull requests, so the graph stops after commit.
    """

    name = "directory"
    supports_pull_requests = False
    supports_issue_listing = False

    def __init__(self, settings: Settings, source: Path) -> None:
        self.settings = settings
        self.source = source.resolve()

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:  # noqa: ARG002 - interface signature
        if not self.source.is_dir():
            raise GitError(f"source repository not found: {self.source}")
        if workspace.exists():
            shutil.rmtree(workspace)
        workspace.mkdir(parents=True, exist_ok=True)

        if (self.source / ".git").is_dir():
            await self._extract_tracked(workspace)
        else:
            shutil.copytree(
                self.source,
                workspace,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(".git"),
            )

        home = self.settings.workspaces_dir / ".git-home"
        await _git(workspace, "init", "-b", "main", "--quiet", home=home)
        _write_exclude(workspace)
        await _git(workspace, "add", "-A", home=home)
        await _git(
            workspace,
            "commit",
            "--quiet",
            "-m",
            "Initial workspace state",
            home=home,
        )
        return await _git(workspace, "rev-parse", "HEAD", home=home)

    async def _extract_tracked(self, workspace: Path) -> None:
        """Copy tracked content only, so the workspace starts without history."""
        archive = await asyncio.create_subprocess_exec(
            "git",
            "-C",
            str(self.source),
            "archive",
            "HEAD",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await archive.communicate()
        if archive.returncode != 0:
            raise GitError(f"git archive failed: {stderr.decode(errors='replace')}")
        tar = await asyncio.create_subprocess_exec(
            "tar",
            "-x",
            "-C",
            str(workspace),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, tar_err = await tar.communicate(stdout)
        if tar.returncode != 0:
            raise GitError(f"tar extract failed: {tar_err.decode(errors='replace')}")

    async def _rebase_noop(self, workspace: Path, reason: str) -> RebaseResult:
        """The explicit no-op answer of a provider without an upstream.

        The head is reported best effort so callers can record it, but a
        no-op never fails: there is nothing to move and nothing to lose.
        """
        home = self.settings.workspaces_dir / ".git-home"
        try:
            head = await _git(workspace, "rev-parse", "HEAD", home=home)
        except GitError:
            head = None
        return RebaseResult(status="noop", head_sha=head, output=reason)

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:  # noqa: ARG002 - interface signature
        """No upstream to rebase onto: the copied tree is already the base."""
        return await self._rebase_noop(
            workspace,
            "the directory provider has no upstream; the workspace is already current",
        )

    async def continue_rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:  # noqa: ARG002 - interface signature
        """No upstream means a rebase is never stopped: nothing to continue.

        The explicit ``noop`` answer keeps callers working with providers
        without an upstream from special-casing the continuation.
        """
        return await self._rebase_noop(
            workspace,
            "the directory provider never stops a rebase; there is nothing to continue",
        )

    async def commit(
        self, workspace: Path, message: str, *, amend: bool = False
    ) -> tuple[str, str]:
        home = self.settings.workspaces_dir / ".git-home"
        await _git(workspace, "add", "-A", home=home)
        staged = _split_nul(
            await _git(workspace, "diff", "--cached", "--name-only", "-z", home=home)
        )
        guard_staged_commit(workspace, staged, self.settings)
        await _git(workspace, *_commit_args(message, amend), home=home)
        branch = await _git(workspace, "rev-parse", "--abbrev-ref", "HEAD", home=home)
        sha = await _git(workspace, "rev-parse", "HEAD", home=home)
        return branch, sha

    async def diff(
        self, workspace: Path, base_sha: str | None = None
    ) -> tuple[str, list[str]]:
        home = self.settings.workspaces_dir / ".git-home"
        base = base_sha or await _git(
            workspace, "rev-list", "--max-parents=0", "HEAD", home=home
        )
        diff = await _git(workspace, "diff", "--no-color", base, "HEAD", home=home)
        names = await _git(
            workspace, "diff", "--name-only", base, "HEAD", home=home
        )
        files = [line for line in names.splitlines() if line.strip()]
        return diff, files

    async def root_files(self, repo_ref: str | None, names: tuple[str, ...]) -> dict[str, str]:  # noqa: ARG002 - interface signature
        return {
            name: (self.source / name).read_text(encoding="utf-8", errors="replace")
            for name in names
            if (self.source / name).is_file()
        }

    async def has_uncommitted_changes(self, workspace: Path) -> bool:
        home = self.settings.workspaces_dir / ".git-home"
        status = await _git(workspace, "status", "--porcelain", home=home)
        return bool(status.strip())

    async def issue_content(self, repo_ref: str | None, issue: str | None) -> str:  # noqa: ARG002 - interface signature
        """A copied tree has no issue source to resolve a reference against."""
        if not issue:
            return ""
        raise GitError("this repository provider cannot load issues")

    async def list_open_issues(self, repo_ref: str | None) -> list[IssueSummary]:  # noqa: ARG002 - interface signature
        raise GitError("this repository provider has no issues to list")

    async def publish(
        self,
        workspace: Path,  # noqa: ARG002 - interface signature
        *,
        repo_ref: str | None,  # noqa: ARG002 - interface signature
        title: str,  # noqa: ARG002 - interface signature
        body: str,  # noqa: ARG002 - interface signature
    ) -> PullRequest | None:
        return None

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str  # noqa: ARG002 - interface signature
    ) -> str:
        raise GitError("this provider does not support pull requests")

    async def close_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:  # noqa: ARG002 - interface signature
        raise GitError("this provider does not support pull requests")

    async def sync_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:  # noqa: ARG002 - interface signature
        raise GitError("this provider does not support pull requests")


class GitHubRepoProvider:
    name = "github"
    supports_pull_requests = True
    supports_issue_listing = True

    def __init__(self, settings: Settings, client: GitHubClient | None = None) -> None:
        self.settings = settings
        self.github = client or GitHubClient(settings)
        self._workspace_home = settings.workspaces_dir / ".git-home"
        self._mirror_home = settings.mirrors_dir / ".git-home"

    # ── helpers ─────────────────────────────────────────────────────────────

    def _ref(self, repo_ref: str | None) -> RepoRef:
        if not repo_ref:
            raise GitError("the GitHub provider needs a repository such as 'owner/name'")
        try:
            return parse_repo_ref(repo_ref)
        except GitHubError as exc:
            raise GitError(str(exc)) from exc

    def _remote_url(self, ref: RepoRef) -> str:
        base = self.settings.github_git_url.rstrip("/")
        return f"{base}/{ref.owner}/{ref.name}.git"

    def _mirror_path(self, ref: RepoRef) -> Path:
        safe = f"{ref.owner}--{ref.name}".replace("/", "-")
        return self.settings.mirrors_dir / f"{safe}.git"

    async def _ensure_mirror(self, ref: RepoRef) -> Path:
        mirror = self._mirror_path(ref)
        if not (mirror / "HEAD").exists():
            if mirror.exists():
                shutil.rmtree(mirror)
            mirror.parent.mkdir(parents=True, exist_ok=True)
            await _git(
                mirror.parent,
                "clone",
                "--mirror",
                "--quiet",
                self._remote_url(ref),
                str(mirror),
                home=self._mirror_home,
                token=self.settings.github_token,
            )
        else:
            await _git(
                mirror,
                "remote",
                "update",
                "--prune",
                home=self._mirror_home,
                token=self.settings.github_token,
            )
        return mirror

    async def _default_branch(self, mirror: Path) -> str:
        try:
            value = await _git(
                mirror,
                "symbolic-ref",
                "--short",
                "HEAD",
                home=self._mirror_home,
            )
            return value or "main"
        except GitError:
            return "main"

    def _git_dir(self, workspace: Path) -> Path:
        """Git metadata for a run lives outside the sandbox-mounted workspace."""
        return self.settings.git_dirs_dir / f"{workspace.name}.git"

    async def _wgit(self, workspace: Path, *args: str, token: str | None = None) -> str:
        """Backend git against a workspace, addressing the git dir explicitly."""
        return await _git(
            workspace,
            *args,
            home=self._workspace_home,
            token=token,
            git_dir=self._git_dir(workspace),
            work_tree=workspace,
        )

    async def _branch(self, workspace: Path) -> str:
        return await self._wgit(workspace, "rev-parse", "--abbrev-ref", "HEAD")

    def _rebase_in_progress(self, workspace: Path) -> bool:
        """Whether a stopped rebase currently owns this run's git dir."""
        git_dir = self._git_dir(workspace)
        return (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()

    async def _unmerged_paths(self, workspace: Path) -> list[str]:
        """The paths a stopped replay (or a failed restore) left unmerged."""
        try:
            names = await self._wgit(workspace, "diff", "--name-only", "--diff-filter=U")
        except GitError:
            return []
        return [line for line in names.splitlines() if line.strip()]

    async def _configured_base_branch(self, workspace: Path) -> str | None:
        """The per-run base branch `prepare` recorded, if the run has one."""
        try:
            value = await self._wgit(workspace, "config", "openfactory.baseBranch")
        except GitError:
            return None
        return value.strip() or None

    async def _base_branch(self, workspace: Path, mirror: Path) -> str:
        """The branch this run is based on: the per-run record, else the default."""
        return (
            await self._configured_base_branch(workspace)
            or self.settings.repo_default_branch
            or await self._default_branch(mirror)
        )

    async def _remote_tip(self, workspace: Path, base: str) -> str | None:
        """The fetched tip of `origin/<base>`, or None when it is unknown."""
        try:
            return await self._wgit(
                workspace,
                "rev-parse",
                "--verify",
                "--quiet",
                f"refs/remotes/origin/{base}",
            ) or None
        except GitError:
            return None

    async def _snapshot_ref(self, workspace: Path) -> str | None:
        """The stash ref holding the pre-rebase work snapshot, if one is kept.

        The snapshot is this provider's own temporary state, so it is found by
        its message rather than assumed to be a particular index. It exists
        exactly while a move — or that move's restoration — is still in
        flight; a landed move consumes it.
        """
        try:
            listing = await self._wgit(workspace, "stash", "list")
        except GitError:
            return None
        for line in listing.splitlines():
            if _SNAPSHOT_MESSAGE in line:
                return line.split(":", 1)[0].strip() or None
        return None

    async def _run_branch_head(self, workspace: Path) -> str | None:
        """Where the run branch itself sits, even while a replay is stopped.

        Mid-rebase HEAD is only the detached replay position; the branch ref
        stays put until the replay lands, so it is the honest head to report.
        """
        branch = f"openfactory/{_slug(workspace.name)}"
        try:
            return (
                await self._wgit(
                    workspace, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"
                )
                or None
            )
        except GitError:
            return None

    async def _base_reached(self, workspace: Path, base: str) -> bool:
        """Whether HEAD already carries the fetched tip of `origin/<base>`."""
        try:
            await self._wgit(
                workspace,
                "merge-base",
                "--is-ancestor",
                f"refs/remotes/origin/{base}",
                "HEAD",
            )
            return True
        except GitError:
            return False

    async def _stage_resolutions(
        self, workspace: Path, unmerged: list[str], *, everything: bool = False
    ) -> list[str]:
        """Read the implementer's edits back and stage them as the resolution.

        Every path the stopped operation marked unmerged must now be gone (a
        deletion is a resolution) or carry no whole conflict hunk anymore.
        Once every path passes, the edits are staged on the implementer's
        behalf: with `everything` — a stopped rebase, whose only worktree
        changes are the resolution's own — the whole tree is staged, exactly
        like `commit` does; without it — a half-restored workspace — only the
        conflicted entries are settled, so the rest keeps the exact
        committed-versus-dirty shape the snapshot had. The still-unresolved
        paths are returned, and nothing is staged while there are any.
        """
        unresolved: list[str] = []
        for path in unmerged:
            target = workspace / path
            if not target.is_file():
                continue  # deleted in the workspace: a valid resolution
            text = target.read_text(encoding="utf-8", errors="replace")
            if _has_leftover_markers(text):
                unresolved.append(path)
        if unresolved:
            return unresolved
        if everything:
            await self._wgit(workspace, "add", "-A")
        elif unmerged:
            # `add -A -- <paths>` settles exactly the conflicted entries:
            # present files by their content, missing ones as deletions.
            await self._wgit(workspace, "add", "-A", "--", *unmerged)
        # Staging settles every unmerged entry it covers; a path it still
        # cannot reach from file edits is reported back the same way.
        return await self._unmerged_paths(workspace)

    # ── RepoProvider ────────────────────────────────────────────────────────

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        ref = self._ref(repo_ref)
        mirror = await self._ensure_mirror(ref)
        default_branch = self.settings.repo_default_branch or await self._default_branch(mirror)

        if workspace.exists():
            shutil.rmtree(workspace)
        git_dir = self._git_dir(workspace)
        if git_dir.exists():
            shutil.rmtree(git_dir)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        await _git(
            workspace.parent,
            "clone",
            "--quiet",
            "--no-hardlinks",
            "--separate-git-dir",
            str(git_dir),
            str(mirror),
            str(workspace),
            home=self._workspace_home,
        )
        # The clone leaves a `.git` pointer file inside the mount; drop it so
        # the agent never sees repo metadata at all. The backend addresses the
        # git dir explicitly, so the pointer is irrelevant to it.
        pointer = workspace / ".git"
        if pointer.is_dir():
            shutil.rmtree(pointer)
        else:
            pointer.unlink(missing_ok=True)
        # The clone's origin is the local mirror: no token, no remote network.
        branch = f"openfactory/{_slug(workspace.name)}"
        await self._wgit(workspace, "checkout", "-B", branch, f"origin/{default_branch}")
        await self._wgit(workspace, "config", "openfactory.baseBranch", default_branch)
        _write_exclude(workspace, git_dir)
        return await self._wgit(workspace, "rev-parse", "HEAD")

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        """Start a rebase onto the latest selected base, keeping all work.

        The mirror is refreshed with the backend token and the run's git dir
        fetches from it, so the workspace still never sees a credential. The
        branch is then rebased onto `origin/<openfactory.baseBranch>`.

        Committed work is replayed. Staged, unstaged, and untracked work is
        snapshotted aside — a ref in the backend-owned git dir, not a commit
        on the branch — and restored exactly once the rebase lands, so no
        temporary WIP commit is ever left behind. A conflict is returned, not
        raised: the stopped rebase keeps both sides of every conflict in the
        workspace files, where they can be resolved, and the snapshot is kept
        aside to be restored when the rebase continues — `continue_rebase`
        drives that continuation from the implementer's edits.
        """
        # A rebase stopped by an earlier attempt already is the resolvable
        # state this method produces: report it, never restart over it.
        if self._rebase_in_progress(workspace):
            return await self._still_stopped(
                workspace,
                "a rebase is already in progress in this workspace; resolve "
                "the marked files and continue it instead of starting another",
            )
        # A half-finished restoration of an earlier move is just as mid-flight:
        # starting a second cycle here would stack snapshots over unresolved
        # work. It too is reported, never restarted over.
        if await self._snapshot_ref(workspace) is not None:
            return await self._still_stopped(
                workspace,
                "restoring the uncommitted work taken aside before an "
                "earlier move is still in progress; resolve the marked "
                "files and continue it instead of starting another move",
            )

        ref = self._ref(repo_ref)
        mirror = await self._ensure_mirror(ref)
        await self._wgit(workspace, "fetch", "--quiet", "--prune", "origin")
        base = await self._base_branch(workspace, mirror)
        base_sha = await self._remote_tip(workspace, base)
        if not base_sha:
            raise GitError(f"the base branch {base!r} does not exist on the upstream mirror")
        return await self._replay(workspace, base, base_sha)

    async def _still_stopped(self, workspace: Path, explanation: str) -> RebaseResult:
        """The report for a move an earlier attempt left mid-flight."""
        base = await self._configured_base_branch(workspace)
        conflicts = await self._unmerged_paths(workspace)
        return RebaseResult(
            status="conflict",
            base_branch=base,
            base_sha=await self._remote_tip(workspace, base) if base else None,
            head_sha=await self._run_branch_head(workspace),
            conflicts=conflicts,
            output=f"{explanation}{_marked_files(conflicts)}",
        )

    async def _set_aside(self, workspace: Path) -> bool:
        """Snapshot everything dirty aside — untracked files included — so the
        replay has a clean tree and cannot clobber it."""
        dirty = bool(await self._wgit(workspace, "status", "--porcelain"))
        if dirty:
            await self._wgit(
                workspace,
                "stash",
                "push",
                "--quiet",
                "--include-untracked",
                "-m",
                _SNAPSHOT_MESSAGE,
            )
        return dirty

    async def _put_back(self, workspace: Path, failure: GitError) -> None:
        """Restore the snapshot after a rebase that cannot be resolved."""
        try:
            await self._wgit(workspace, "stash", "pop", "--quiet", "--index")
        except GitError as restore_error:
            raise GitError(
                f"{failure}\nrestoring the workspace snapshot also failed "
                f"({restore_error}); the snapshot is kept in the run's "
                "git metadata, so no work is lost"
            ) from failure

    async def _replay(self, workspace: Path, base: str, base_sha: str) -> RebaseResult:
        head_before = await self._wgit(workspace, "rev-parse", "HEAD")
        stashed = await self._set_aside(workspace)
        try:
            output = await self._wgit(workspace, "rebase", f"origin/{base}")
        except GitError as exc:
            conflicts = await self._unmerged_paths(workspace)
            if conflicts or self._rebase_in_progress(workspace):
                # Leave the stopped rebase in place — the workspace carries
                # both sides of every conflict, so it stays resolvable there.
                # The snapshot stays aside for the same reason: it is restored
                # when the rebase continues, never discarded.
                return RebaseResult(
                    status="conflict",
                    base_branch=base,
                    base_sha=base_sha,
                    head_sha=head_before,
                    conflicts=conflicts,
                    output=_stopped_report(base, conflicts, exc, stashed),
                )
            # A failure nothing can resolve must not strand the workspace:
            # put the snapshot back — `pop` also drops it, so no temporary
            # state is left behind — and surface the error.
            if stashed:
                await self._put_back(workspace, exc)
            raise

        # The rebase landed: restore the pre-gate work exactly and report the
        # move from its new head.
        return await self._finish_move(workspace, base, base_sha, output)

    async def continue_rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        """Finish the stopped move from the implementer's workspace edits.

        The operation still in flight decides what continuing means: a stopped
        rebase replays its remaining commits, a half-done restoration puts the
        pre-gate uncommitted work back. Either way the implementer only ever
        edited files; this validates those edits, stages them, and drives Git
        itself — so no editor, no credential, and no `.git` is ever theirs to
        need. Both states live in the backend-owned git dir, so a restarted
        backend resumes the same operation instead of starting another.
        """
        if self._rebase_in_progress(workspace):
            return await self._continue_rebase(workspace)
        snapshot = await self._snapshot_ref(workspace)
        if snapshot is not None:
            return await self._continue_restore(workspace, repo_ref, snapshot)
        raise GitError(
            "no stopped rebase or pending restoration is in progress in this "
            "workspace; start a rebase first"
        )

    async def _unresolved_result(
        self, workspace: Path, base: str | None, base_sha: str | None, unresolved: list[str]
    ) -> RebaseResult:
        """The report for edits that still leave whole conflict hunks behind."""
        return RebaseResult(
            status="conflict",
            base_branch=base,
            base_sha=base_sha,
            head_sha=await self._run_branch_head(workspace),
            conflicts=unresolved,
            output=(
                "these files still carry a whole conflict hunk; finish the "
                "resolution in the workspace and the move will be continued "
                f"for you:{_marked_files(unresolved)}"
            ),
        )

    async def _continue_rebase(self, workspace: Path) -> RebaseResult:
        """Stage the resolutions and replay the remaining commits."""
        base = await self._configured_base_branch(workspace)
        base_sha = await self._remote_tip(workspace, base) if base else None
        onto = f"origin/{base}" if base else "the latest base"

        unresolved = await self._stage_resolutions(
            workspace, await self._unmerged_paths(workspace), everything=True
        )
        if unresolved:
            return await self._unresolved_result(workspace, base, base_sha, unresolved)

        try:
            # `--continue` replays what is left with the original commit
            # messages: the editor is pointed at `true`, so nothing ever
            # waits on a terminal.
            output = await self._wgit(
                workspace, "-c", "core.editor=true", "rebase", "--continue"
            )
        except GitError as exc:
            conflicts = await self._unmerged_paths(workspace)
            if conflicts or self._rebase_in_progress(workspace):
                # The next replayed commit stopped on conflicts of its own —
                # the same resolvable state `rebase` reports, never an error.
                report = (
                    f"continuing the rebase onto {onto} stopped with new "
                    f"conflicts; resolve the marked files in the workspace to "
                    f"keep going:{_marked_files(conflicts)}\n{exc}"
                )
                if await self._snapshot_ref(workspace) is not None:
                    report += (
                        "\nthe uncommitted work taken aside before the rebase "
                        "is still kept safe and is restored once it lands"
                    )
                return RebaseResult(
                    status="conflict",
                    base_branch=base,
                    base_sha=base_sha,
                    head_sha=await self._run_branch_head(workspace),
                    conflicts=conflicts,
                    output=report,
                )
            raise

        return await self._finish_move(workspace, base, base_sha, output)

    async def _continue_restore(
        self, workspace: Path, repo_ref: str | None, snapshot: str
    ) -> RebaseResult:
        """Finish a half-done restoration of the pre-gate uncommitted work."""
        base = await self._configured_base_branch(workspace)
        base_sha = await self._remote_tip(workspace, base) if base else None
        unmerged = await self._unmerged_paths(workspace)

        if unmerged:
            # The restoration ran and collided with the moved base: its files
            # carry both sides, exactly like a stopped rebase's, and the
            # implementer's edits are the resolution. Only those entries are
            # staged, so the cleanly restored work keeps its exact shape.
            unresolved = await self._stage_resolutions(workspace, unmerged)
            if unresolved:
                return await self._unresolved_result(workspace, base, base_sha, unresolved)
            # Everything the snapshot held is back in place — merged cleanly
            # where it could be, resolved from the marked files where it could
            # not — so the ref itself is spent.
            await self._wgit(workspace, "stash", "drop", "--quiet", snapshot)
            return RebaseResult(
                status="complete",
                base_branch=base,
                base_sha=base_sha,
                head_sha=await self._wgit(workspace, "rev-parse", "HEAD"),
                output=(
                    "the uncommitted work taken aside before the move is "
                    "restored; the move onto the latest base is complete"
                ),
            )

        # Nothing is marked, so the restoration itself never ran. Which step of
        # the move was interrupted hangs on the base: a base the branch
        # already carries means the replay landed and only the restore is
        # missing; one it does not carry means the move was interrupted
        # before its replay ever began, so the work goes back and the move
        # runs again from the top — resumed, never duplicated.
        if base and base_sha and not await self._base_reached(workspace, base):
            try:
                await self._wgit(workspace, "stash", "pop", "--quiet", "--index")
            except GitError as exc:
                return await self._pop_conflict(workspace, base, base_sha, exc)
            return await self.rebase(workspace, repo_ref)
        return await self._finish_move(
            workspace,
            base,
            base_sha,
            "the rebase had already landed; the uncommitted work taken aside "
            "before it is restored",
        )

    async def _finish_move(
        self, workspace: Path, base: str | None, base_sha: str | None, output: str
    ) -> RebaseResult:
        """The replay has landed: put the pre-gate work back and report the move.

        `pop` restores the exact committed-versus-dirty shape — staged files
        stay staged, untracked ones untracked — and drops the snapshot in the
        same step, so a landed move leaves nothing temporary behind. A
        colliding snapshot is one more resolvable stop: the workspace carries
        both sides of the collision and the snapshot waits for the continue.
        """
        head_after = await self._wgit(workspace, "rev-parse", "HEAD")
        if await self._snapshot_ref(workspace) is not None:
            try:
                await self._wgit(workspace, "stash", "pop", "--quiet", "--index")
            except GitError as exc:
                return await self._pop_conflict(workspace, base, base_sha, exc)
        return RebaseResult(
            status="complete",
            base_branch=base,
            base_sha=base_sha,
            head_sha=head_after,
            output=output,
        )

    async def _pop_conflict(
        self, workspace: Path, base: str | None, base_sha: str | None, exc: GitError
    ) -> RebaseResult:
        """A snapshot `pop` that failed: resolvable, or kept and raised.

        Files the pop marked conflicted carry both sides, exactly like a
        stopped rebase's, and are resolved by editing them; a failure that
        marked nothing is not reachable from file edits, so the snapshot is
        kept and the error surfaced — no work is ever lost.
        """
        conflicts = await self._unmerged_paths(workspace)
        if conflicts or self._rebase_in_progress(workspace):
            return RebaseResult(
                status="conflict",
                base_branch=base,
                base_sha=base_sha,
                head_sha=await self._run_branch_head(workspace),
                conflicts=conflicts,
                output=(
                    "restoring the uncommitted work taken aside before the move "
                    "conflicted; resolve the marked files in the workspace to "
                    f"finish:{_marked_files(conflicts)}\n{exc}"
                ),
            )
        raise GitError(
            f"restoring the workspace snapshot failed without marking any file "
            f"conflicted ({exc}); the snapshot is kept in the run's git "
            "metadata, so no work is lost"
        ) from exc

    async def commit(
        self, workspace: Path, message: str, *, amend: bool = False
    ) -> tuple[str, str]:
        await self._wgit(workspace, "add", "-A")
        staged = _split_nul(
            await self._wgit(workspace, "diff", "--cached", "--name-only", "-z")
        )
        guard_staged_commit(workspace, staged, self.settings)
        await self._wgit(workspace, *_commit_args(message, amend))
        branch = await self._branch(workspace)
        sha = await self._wgit(workspace, "rev-parse", "HEAD")
        return branch, sha

    async def diff(self, workspace: Path, base_sha: str | None = None) -> tuple[str, list[str]]:
        base = base_sha
        if not base:
            base = await self._wgit(workspace, "rev-list", "--max-parents=0", "HEAD")
        diff = await self._wgit(workspace, "diff", "--no-color", base, "HEAD")
        names = await self._wgit(workspace, "diff", "--name-only", base, "HEAD")
        return diff, [line for line in names.splitlines() if line.strip()]

    async def root_files(self, repo_ref: str | None, names: tuple[str, ...]) -> dict[str, str]:
        mirror = await self._ensure_mirror(self._ref(repo_ref))
        branch = self.settings.repo_default_branch or await self._default_branch(mirror)
        listed = await _git(
            mirror, "ls-tree", "--name-only", branch, *names, home=self._mirror_home
        )
        return {
            name: await _git(mirror, "show", f"{branch}:{name}", home=self._mirror_home)
            for name in listed.splitlines()
        }

    async def has_uncommitted_changes(self, workspace: Path) -> bool:
        status = await self._wgit(workspace, "status", "--porcelain")
        return bool(status.strip())

    async def issue_content(self, repo_ref: str | None, issue: str | None) -> str:
        """The selected issue's full text — the prompt for an issue-driven run.

        The backend owns the token and makes this one call; only the returned
        text ever crosses toward the agent, which has no GitHub access at
        all. A failure is raised, never swallowed: without this content the
        run has no prompt.
        """
        number = issue_number(issue)
        if not number:
            raise GitError(f"the issue reference {issue!r} does not name an issue number")
        ref = self._ref(repo_ref)
        try:
            payload = await self.github.get_issue(ref, int(number))
        except GitHubError as exc:
            raise GitError(f"could not load the selected issue #{number}: {exc}") from exc
        title = str(payload.get("title") or "").strip()
        body = str(payload.get("body") or "").strip()
        labels = ", ".join(
            str(label.get("name")) for label in payload.get("labels", []) if isinstance(label, dict)
        )
        parts = [f"Issue #{number}: {title}", body]
        if labels:
            parts.append(f"Labels: {labels}")
        return "\n\n".join(part for part in parts if part)

    async def list_open_issues(self, repo_ref: str | None) -> list[IssueSummary]:
        """The repository's open issues as the picker shows them: title-grade.

        The issue's content is not part of the listing — it is pulled by
        `issue_content` when a selected issue's run actually starts.
        """
        ref = self._ref(repo_ref)
        try:
            items = await self.github.list_issues(ref)
        except GitHubError as exc:
            raise GitError(str(exc)) from exc
        return [
            IssueSummary(
                number=int(item.get("number") or 0),
                title=str(item.get("title") or ""),
                url=str(item.get("html_url") or ""),
                labels=[
                    str(label.get("name"))
                    for label in item.get("labels", [])
                    if isinstance(label, dict)
                ],
            )
            for item in items
        ]

    async def publish(
        self,
        workspace: Path,
        *,
        repo_ref: str | None,
        title: str,
        body: str,
    ) -> PullRequest | None:
        ref = self._ref(repo_ref)
        branch = await self._branch(workspace)
        if not re.match(r"^[A-Za-z0-9._/-]+$", branch):
            raise GitError(f"refusing to push unsafe branch name {branch!r}")
        base = await self._wgit(workspace, "config", "openfactory.baseBranch") or "main"
        await self._wgit(
            workspace,
            "push",
            "--quiet",
            self._remote_url(ref),
            f"HEAD:refs/heads/{branch}",
            token=self.settings.github_token,
        )
        return await self.github.create_pull_request(
            ref,
            title=title,
            head=branch,
            base=base,
            body=body,
        )

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str
    ) -> str:
        ref = self._ref(repo_ref)
        return await self.github.merge_pull_request(
            ref,
            number,
            merge_method=self.settings.github_merge_method,
            commit_title=title,
        )

    async def close_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        ref = self._ref(repo_ref)
        return await self.github.close_pull_request(ref, number)

    async def sync_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        ref = self._ref(repo_ref)
        return await self.github.get_pull_request(ref, number)


_REPO_FACTORIES: dict[str, Callable[[Settings], RepoProvider]] = {
    "github": GitHubRepoProvider,
}


def register_repo_provider(name: str, factory: Callable[[Settings], RepoProvider]) -> None:
    _REPO_FACTORIES[name] = factory


def available_repo_providers() -> dict[str, Callable[[Settings], RepoProvider]]:
    return dict(_REPO_FACTORIES)


def get_repo_provider(settings: Settings, repo_ref: str | None) -> RepoProvider:  # noqa: ARG001 - interface signature
    name = settings.repo_connector
    try:
        factory = _REPO_FACTORIES[name]
    except KeyError as exc:
        choices = ", ".join(sorted(_REPO_FACTORIES))
        raise GitError(f"unknown repo connector {name!r} (choose from {choices})") from exc
    return factory(settings)


def _write_exclude(workspace: Path, git_dir: Path | None = None) -> None:
    """Keep factory-managed files out of commits, via the repo's local exclude."""
    repo = git_dir if git_dir is not None else workspace / ".git"
    exclude = repo / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    exclude.write_text(_EXCLUDE_LINES, encoding="utf-8")
