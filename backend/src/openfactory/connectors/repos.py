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
from .github import GitHubClient, GitHubError, PullRequest, RepoRef, git_auth_args, parse_repo_ref

GIT_IDENTITY = (
    "-c",
    "user.name=OpenFactory",
    "-c",
    "user.email=openfactory@localhost",
)

_EXCLUDE_LINES = (
    ".git-home/\n"
    "opencode.json\n"
    "opencode.jsonc\n"
    ".opencode/\n"
    "AGENTS.md\n"
)


class GitError(RuntimeError):
    pass


def _display(args: tuple[str, ...]) -> str:
    return " ".join(
        "<redacted>" if arg.startswith("http.extraHeader=") else arg for arg in args
    )


async def _git(
    cwd: Path,
    *args: str,
    home: Path | None = None,
    token: str | None = None,
    git_dir: Path | None = None,
    work_tree: Path | None = None,
) -> str:
    home = home or (cwd / ".git-home")
    home.mkdir(parents=True, exist_ok=True)
    auth = git_auth_args(token)
    # Address repos explicitly when the git dir lives outside the work tree:
    # nothing inside the (agent-owned) work tree can then redirect git — not a
    # rewritten `.git` pointer, config, or hooks.
    scope: tuple[str, ...] = ()
    if git_dir is not None:
        scope = ("--git-dir", str(git_dir), "--work-tree", str(work_tree or cwd))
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


@dataclass
class RebaseResult:
    """What happened when a rebase onto the latest selected base was started.

    ``status`` is one of:

    - ``complete`` — the branch now sits on the latest base. Committed work
      was replayed onto it and the workspace kept its exact committed-versus-
      dirty shape; no temporary commit was left behind.
    - ``conflict`` — the move stopped. The workspace files carry both sides
      of every conflict (so they can be resolved there) and ``conflicts`` /
      ``output`` report the paths and git's own message.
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

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        """Create a clean checkout in `workspace`; return the base commit sha."""

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        """Start a rebase onto the latest selected base, keeping all work.

        Committed work is replayed; staged, unstaged, and untracked work is
        preserved exactly. A conflict is reported in the result — never raised
        and never discarded — with the workspace left resolvable.
        """

    async def commit(self, workspace: Path, message: str) -> tuple[str, str]:
        """Stage and commit everything; return `(branch, sha)`."""

    async def diff(self, workspace: Path, base_sha: str | None = None) -> tuple[str, list[str]]:
        """Return `(unified diff, changed file paths)` for the whole run."""

    async def issue_context(self, repo_ref: str | None, issue: str | None) -> str:
        """Return optional issue text to add to the planning context."""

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

    def __init__(self, settings: Settings, source: Path) -> None:
        self.settings = settings
        self.source = source.resolve()

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        if not self.source.is_dir():
            raise GitError(f"source repository not found: {self.source}")
        if workspace.exists():
            shutil.rmtree(workspace)
        workspace.mkdir(parents=True, exist_ok=True)

        if (self.source / ".git").is_dir():
            # Copy tracked content only, so the workspace starts without history.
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

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        """No upstream to rebase onto: the copied tree is already the base."""
        return await self._rebase_noop(
            workspace,
            "the directory provider has no upstream; the workspace is already current",
        )

    async def commit(self, workspace: Path, message: str) -> tuple[str, str]:
        home = self.settings.workspaces_dir / ".git-home"
        await _git(workspace, "add", "-A", home=home)
        await _git(
            workspace, "commit", "--quiet", "--allow-empty", "-m", message, home=home
        )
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

    async def issue_context(self, repo_ref: str | None, issue: str | None) -> str:
        return ""

    async def publish(
        self,
        workspace: Path,
        *,
        repo_ref: str | None,
        title: str,
        body: str,
    ) -> PullRequest | None:
        return None

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str
    ) -> str:
        raise GitError("this provider does not support pull requests")

    async def close_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        raise GitError("this provider does not support pull requests")

    async def sync_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        raise GitError("this provider does not support pull requests")


class GitHubRepoProvider:
    name = "github"
    supports_pull_requests = True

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
        aside to be restored when the rebase continues.
        """
        # A rebase stopped by an earlier attempt already is the resolvable
        # state this method produces: report it, never restart over it.
        if self._rebase_in_progress(workspace):
            base = await self._configured_base_branch(workspace)
            return RebaseResult(
                status="conflict",
                base_branch=base,
                base_sha=await self._remote_tip(workspace, base) if base else None,
                conflicts=await self._unmerged_paths(workspace),
                output=(
                    "a rebase is already in progress in this workspace; resolve "
                    "the marked files and continue it instead of starting another"
                ),
            )

        ref = self._ref(repo_ref)
        mirror = await self._ensure_mirror(ref)
        await self._wgit(workspace, "fetch", "--quiet", "--prune", "origin")
        base = await self._base_branch(workspace, mirror)
        base_sha = await self._remote_tip(workspace, base)
        if not base_sha:
            raise GitError(f"the base branch {base!r} does not exist on the upstream mirror")
        head_before = await self._wgit(workspace, "rev-parse", "HEAD")

        # The replay needs a clean tree. Snapshot everything dirty aside —
        # untracked files included — so the rebase cannot clobber it.
        stashed = bool(await self._wgit(workspace, "status", "--porcelain"))
        if stashed:
            await self._wgit(
                workspace,
                "stash",
                "push",
                "--quiet",
                "--include-untracked",
                "-m",
                "openfactory: snapshot before rebase",
            )

        try:
            output = await self._wgit(workspace, "rebase", f"origin/{base}")
        except GitError as exc:
            conflicts = await self._unmerged_paths(workspace)
            if conflicts or self._rebase_in_progress(workspace):
                # Leave the stopped rebase in place — the workspace carries
                # both sides of every conflict, so it stays resolvable there.
                # The snapshot stays aside for the same reason: it is restored
                # when the rebase continues, never discarded.
                report = (
                    f"the rebase onto origin/{base} stopped with conflicts; resolve "
                    f"the marked files in the workspace to continue it:\n{exc}"
                )
                if stashed:
                    report += (
                        "\nthe uncommitted work snapshot taken before the rebase is "
                        "kept aside and is restored once the rebase continues"
                    )
                return RebaseResult(
                    status="conflict",
                    base_branch=base,
                    base_sha=base_sha,
                    head_sha=head_before,
                    conflicts=conflicts,
                    output=report,
                )
            # A failure nothing can resolve must not strand the workspace:
            # put the snapshot back and surface the error.
            if stashed:
                try:
                    await self._wgit(workspace, "stash", "apply", "--quiet", "--index")
                except GitError as restore_error:
                    raise GitError(
                        f"{exc}\nrestoring the workspace snapshot also failed "
                        f"({restore_error}); the snapshot is kept in the run's "
                        "git metadata, so no work is lost"
                    ) from exc
            raise

        # The rebase landed: the branch (and so its head) has already moved.
        head_after = await self._wgit(workspace, "rev-parse", "HEAD")

        if stashed:
            # Restore the exact committed-versus-dirty shape — staged files
            # stay staged, unstaged ones unstaged, untracked ones untracked —
            # then drop the snapshot: nothing temporary is left behind.
            try:
                await self._wgit(workspace, "stash", "apply", "--quiet", "--index")
            except GitError as exc:
                # The branch moved but the implementer's dirty work collides
                # with it: git has merged both sides into the workspace files,
                # so this too is resolvable there, with the snapshot kept.
                return RebaseResult(
                    status="conflict",
                    base_branch=base,
                    base_sha=base_sha,
                    head_sha=head_after,
                    conflicts=await self._unmerged_paths(workspace),
                    output=(
                        f"the rebase onto origin/{base} landed, but restoring the "
                        f"workspace conflicted; resolve the marked files:\n{exc}"
                    ),
                )
            await self._wgit(workspace, "stash", "drop", "--quiet")

        return RebaseResult(
            status="complete",
            base_branch=base,
            base_sha=base_sha,
            head_sha=head_after,
            output=output,
        )

    async def commit(self, workspace: Path, message: str) -> tuple[str, str]:
        await self._wgit(workspace, "add", "-A")
        await self._wgit(
            workspace,
            "commit",
            "--quiet",
            "--allow-empty",
            "-m",
            message,
        )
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

    async def issue_context(self, repo_ref: str | None, issue: str | None) -> str:
        if not issue:
            return ""
        match = re.search(r"(\d+)\s*$", issue.strip())
        if not match:
            return ""
        ref = self._ref(repo_ref)
        try:
            payload = await self.github.get_issue(ref, int(match.group(1)))
        except GitHubError:
            return ""
        title = str(payload.get("title") or "").strip()
        body = str(payload.get("body") or "").strip()
        labels = ", ".join(
            str(label.get("name")) for label in payload.get("labels", []) if isinstance(label, dict)
        )
        parts = [f"Issue #{match.group(1)}: {title}", body]
        if labels:
            parts.append(f"Labels: {labels}")
        return "\n\n".join(part for part in parts if part)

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


def get_repo_provider(settings: Settings, repo_ref: str | None) -> RepoProvider:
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
