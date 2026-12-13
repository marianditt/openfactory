from __future__ import annotations

import json
import subprocess
from pathlib import Path

import httpx
import pytest

from openfactory.config import Settings
from openfactory.connectors.github import (
    GitHubClient,
    GitHubError,
    PullRequest,
    git_auth_args,
    parse_repo_ref,
)
from openfactory.connectors.repos import GitHubRepoProvider
from openfactory.connectors.repos import _git as provider_git
from openfactory.testing import FixtureRepoProvider

REPO_ROOT = Path(__file__).resolve().parents[2]


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _workspace_git(git_dir: Path, workspace: Path, *args: str) -> str:
    """Git the way the backend runs it: explicit git dir and work tree."""
    return subprocess.run(
        [
            "git",
            "--git-dir",
            str(git_dir),
            "--work-tree",
            str(workspace),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            *args,
        ],
        cwd=workspace,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _rebase_in_progress(git_dir: Path) -> bool:
    """Whether a stopped rebase owns the run's git metadata."""
    return (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()


async def test_git_declares_the_workspace_safe(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The sandbox owns workspaces as the agent uid; backend git must cope.

    DockerSandbox chowns each workspace to the agent's uid so the agent can edit
    it. Git running as the backend user would refuse with "dubious ownership";
    every provider invocation must declare the workspace safe.
    """
    from openfactory.connectors import repos

    recorded: dict[str, tuple] = {}

    class FakeProcess:
        returncode = 0

        async def communicate(self):
            return b"ok", b""

    async def fake_exec(*argv: object, **kwargs: object):
        recorded["argv"] = tuple(argv)
        return FakeProcess()

    monkeypatch.setattr(repos.asyncio, "create_subprocess_exec", fake_exec)
    await provider_git(tmp_path, "status", home=tmp_path / "home")

    argv = recorded["argv"]
    assert argv[0] == "git"
    assert f"safe.directory={tmp_path}" in argv


class Upstream:
    """The local stand-in for GitHub: a source repository and its bare remote."""

    def __init__(self, source: Path, remote: Path) -> None:
        self.source = source
        self.remote = remote

    def advance(self, branch: str, message: str, files: dict[str, str]) -> str:
        """Edit files, commit them on `branch`, and push to the bare remote.

        Returns the new upstream tip — the sha a run's base moves to.
        """
        _git("checkout", branch, cwd=self.source)
        for name, text in files.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _git("add", "-A", cwd=self.source)
        _git("commit", "-m", message, cwd=self.source)
        _git("push", "--quiet", str(self.remote), f"{branch}:{branch}")
        return _git("rev-parse", "HEAD", cwd=self.source)


@pytest.fixture
def upstream(tmp_path: Path) -> Upstream:
    source = tmp_path / "source"
    source.mkdir()
    _git("init", "-b", "main", cwd=source)
    _git("config", "user.email", "test@example.com", cwd=source)
    _git("config", "user.name", "Test", cwd=source)
    (source / "README.md").write_text("# Demo\n", encoding="utf-8")
    (source / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git("add", "-A", cwd=source)
    _git("commit", "-m", "initial", cwd=source)
    _git("branch", "release", cwd=source)

    remote = tmp_path / "remotes" / "owner" / "name.git"
    remote.parent.mkdir(parents=True)
    _git("clone", "--bare", str(source), str(remote))
    return Upstream(source, remote)


@pytest.fixture
def remote_root(upstream: Upstream) -> Path:
    return upstream.remote


def _run_settings(tmp_path: Path, **overrides: object) -> Settings:
    """Settings whose GitHub is the local bare remote, with per-test overrides."""
    values: dict[str, object] = {
        "_env_file": None,
        "db_path": tmp_path / "db.sqlite",
        "checkpoints_path": tmp_path / "checkpoints.sqlite",
        "workspaces_dir": tmp_path / "workspaces",
        "git_dirs_dir": tmp_path / "gitdirs",
        "mirrors_dir": tmp_path / "mirrors",
        "github_token": "test-token",
        "github_git_url": f"file://{tmp_path / 'remotes'}",
        "github_api_url": "https://api.github.test",
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return _run_settings(tmp_path, repo_default_branch="release")


def _provider(settings: Settings) -> GitHubRepoProvider:
    """A provider whose GitHub API calls stay in-process and token-checked."""
    client = GitHubClient(settings, transport=httpx.MockTransport(FakeGitHub().handler))
    return GitHubRepoProvider(settings, client=client)


class FakeGitHub:
    def __init__(self) -> None:
        self.pulls: dict[int, dict] = {}
        self.merged = False
        self.closed = False
        self.last_pull: dict = {}
        self.last_issue: dict = {}
        self.next_issue_number = 41

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer test-token"
        path = request.url.path
        if request.method == "GET" and path == "/repos/owner/name":
            return httpx.Response(200, json={"default_branch": "main"})
        if request.method == "GET" and path == "/repos/owner/name/issues/3":
            return httpx.Response(
                200,
                json={
                    "title": "Add pagination",
                    "body": "Page the report API.",
                    "labels": [{"name": "feature"}],
                },
            )
        if request.method == "POST" and path == "/repos/owner/name/issues":
            payload = json.loads(request.content)
            self.last_issue = payload
            number = self.next_issue_number
            self.next_issue_number += 1
            return httpx.Response(
                201,
                json={
                    "number": number,
                    "title": payload["title"],
                    "html_url": f"https://github.test/owner/name/issues/{number}",
                },
            )
        if request.method == "POST" and path == "/repos/owner/name/pulls":
            payload = json.loads(request.content)
            self.last_pull = payload
            pr = {
                "number": 7,
                "html_url": "https://github.test/owner/name/pull/7",
                "state": "open",
                "title": payload["title"],
            }
            self.pulls[7] = pr
            return httpx.Response(201, json=pr)
        if request.method == "GET" and path == "/repos/owner/name/pulls/7":
            return httpx.Response(
                200,
                json={
                    **self.pulls[7],
                    "state": "closed" if (self.merged or self.closed) else "open",
                    "merged": self.merged,
                },
            )
        if request.method == "PUT" and path == "/repos/owner/name/pulls/7/merge":
            self.merged = True
            return httpx.Response(200, json={"merged": True, "sha": "merge-sha"})
        if request.method == "PATCH" and path == "/repos/owner/name/pulls/7":
            payload = json.loads(request.content)
            assert payload == {"state": "closed"}
            self.closed = True
            return httpx.Response(200, json={**self.pulls[7], "state": "closed"})
        return httpx.Response(404, json={"message": "not found"})


def test_parse_repo_ref() -> None:
    assert parse_repo_ref("owner/name").full_name == "owner/name"
    assert parse_repo_ref("https://github.com/owner/name.git").full_name == "owner/name"
    assert parse_repo_ref("git@github.com:owner/name.git").full_name == "owner/name"
    with pytest.raises(GitHubError):
        parse_repo_ref("https://gitlab.com/owner/name")
    with pytest.raises(GitHubError):
        parse_repo_ref("just-a-name")


def test_git_auth_args_are_header_only() -> None:
    args = git_auth_args("secret")
    assert args[0] == "-c"
    assert args[1].startswith("http.extraHeader=Authorization: Basic ")
    assert "secret" not in args[1]


async def test_github_provider_clone_commit_push_and_merge(
    settings: Settings, remote_root: Path
) -> None:
    settings.ensure_dirs()
    fake = FakeGitHub()
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))
    provider = GitHubRepoProvider(settings, client=client)
    workspace = settings.workspaces_dir / "run_test"

    base_sha = await provider.prepare(workspace, "owner/name")
    assert base_sha
    git_dir = settings.git_dirs_dir / "run_test.git"
    assert _git("--git-dir", str(git_dir), "config", "openfactory.baseBranch") == "release"
    config = (git_dir / "config").read_text(encoding="utf-8")
    assert "test-token" not in config
    assert str(settings.mirrors_dir) in config  # origin is the backend mirror

    # The sandbox mounts only the workspace, so it must not contain git
    # metadata: nothing the agent owns can repoint git or rewrite hooks/config.
    assert not (workspace / ".git").exists()
    assert (git_dir / "HEAD").is_file()

    issue = await provider.issue_context("owner/name", "3")
    assert "Add pagination" in issue
    assert "feature" in issue

    # Even a planted `.git` inside the agent-owned work tree cannot redirect
    # the backend: it addresses the git dir explicitly on every invocation.
    (workspace / ".git").write_text("gitdir: /tmp/attacker.git", encoding="utf-8")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    branch, sha = await provider.commit(workspace, "change value")
    (workspace / ".git").unlink()
    assert branch.startswith("openfactory/")
    diff, files = await provider.diff(workspace, base_sha)
    assert "app.py" in files
    assert "VALUE = 2" in diff

    pr = await provider.publish(
        workspace, repo_ref="owner/name", title="Change value", body="Closes #3"
    )
    assert isinstance(pr, PullRequest)
    assert pr.number == 7
    assert fake.last_pull["base"] == "release"
    # The branch reached the bare remote without the token entering the workspace.
    remote_heads = _git(
        "--git-dir", str(remote_root), "for-each-ref", "--format=%(refname:short)"
    )
    assert f"refs/heads/{branch}" in remote_heads or branch in remote_heads

    merged_sha = await provider.merge_pull_request("owner/name", 7, title="Change value")
    assert merged_sha == "merge-sha"
    state = await provider.sync_pull_request("owner/name", 7)
    assert state.merged is True


async def test_github_provider_reject_closes_pull_request(
    settings: Settings, remote_root: Path
) -> None:
    """Rejecting a PR closes it on the remote without merging anything."""
    settings.ensure_dirs()
    fake = FakeGitHub()
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))
    provider = GitHubRepoProvider(settings, client=client)
    workspace = settings.workspaces_dir / "run_reject"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
    await provider.commit(workspace, "change the value again")
    pr = await provider.publish(
        workspace, repo_ref="owner/name", title="Change the value again", body=""
    )
    assert pr.number == 7
    assert fake.merged is False

    closed = await provider.close_pull_request("owner/name", 7)
    assert closed.number == 7
    assert closed.state == "closed"
    assert closed.merged is False

    state = await provider.sync_pull_request("owner/name", 7)
    assert state.state == "closed"
    assert state.merged is False


async def test_github_provider_rebase_moves_committed_and_dirty_work(
    tmp_path: Path, upstream: Upstream
) -> None:
    """A rebase onto the latest configured base keeps every kind of work.

    Committed work is replayed and the staged/unstaged/untracked shape is
    restored exactly: the implementer's files survive next to the upstream
    changes, with no temporary WIP commit in the branch and no credential in
    the workspace.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_move"
    git_dir = settings.git_dirs_dir / "run_move.git"

    base_sha = await provider.prepare(workspace, "owner/name")
    # The implementer commits one change and leaves three more in progress:
    # an unstaged edit, a staged new file, and an untracked file.
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    branch, committed_sha = await provider.commit(workspace, "OpenFactory: change value")
    (workspace / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
    (workspace / "notes.md").write_text("staged note\n", encoding="utf-8")
    _workspace_git(git_dir, workspace, "add", "notes.md")
    (workspace / "scratch").mkdir()
    (workspace / "scratch" / "agent.txt").write_text("todo\n", encoding="utf-8")
    shape_before = _workspace_git(git_dir, workspace, "status", "--porcelain")

    upstream_sha = upstream.advance(
        "release", "upstream: add guide", {"docs/guide.md": "guide\n"}
    )

    result = await provider.rebase(workspace, "owner/name")

    assert result.status == "complete"
    assert result.conflicts == []
    assert result.base_branch == "release"
    assert result.base_sha == upstream_sha
    assert result.head_sha and result.head_sha not in {base_sha, upstream_sha}
    assert result.head_sha != committed_sha  # the commit was replayed, not kept
    # The upstream change arrived next to the implementer's work...
    assert (workspace / "docs" / "guide.md").read_text(encoding="utf-8") == "guide\n"
    assert (workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 3\n"
    assert (workspace / "notes.md").read_text(encoding="utf-8") == "staged note\n"
    assert (workspace / "scratch" / "agent.txt").read_text(encoding="utf-8") == "todo\n"
    # ...and the committed-versus-dirty shape is exactly what it was.
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == shape_before
    assert _workspace_git(git_dir, workspace, "rev-parse", "--abbrev-ref", "HEAD") == branch
    assert _workspace_git(git_dir, workspace, "rev-parse", "HEAD") == result.head_sha
    # No WIP commit and no leftover snapshot: the branch holds exactly the
    # replayed implementer commit on top of the moved base.
    subjects = _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines()
    assert subjects == ["OpenFactory: change value", "upstream: add guide", "initial"]
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""
    # The token stayed out of the workspace and out of the git metadata.
    assert not (workspace / ".git").exists()
    assert "test-token" not in (git_dir / "config").read_text(encoding="utf-8")
    for path in workspace.rglob("*"):
        if path.is_file():
            assert "test-token" not in path.read_text(encoding="utf-8", errors="replace")


async def test_github_provider_rebase_uses_the_default_branch_when_unconfigured(
    tmp_path: Path, upstream: Upstream
) -> None:
    """Without a configured branch a run rebases onto the mirror's default."""
    settings = _run_settings(tmp_path)  # no repo_default_branch
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_default"
    git_dir = settings.git_dirs_dir / "run_default.git"

    await provider.prepare(workspace, "owner/name")
    assert _workspace_git(git_dir, workspace, "config", "openfactory.baseBranch") == "main"
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")  # unstaged
    (workspace / "agent_todo.md").write_text("later\n", encoding="utf-8")  # untracked
    shape_before = _workspace_git(git_dir, workspace, "status", "--porcelain")

    upstream_sha = upstream.advance(
        "main", "upstream: add roadmap", {"docs/roadmap.md": "road\n"}
    )

    result = await provider.rebase(workspace, "owner/name")

    assert result.status == "complete"
    assert result.base_branch == "main"
    assert result.base_sha == upstream_sha
    # No commits to replay: the branch fast-forwards onto the moved base and
    # the dirty work rides along unchanged.
    assert result.head_sha == upstream_sha
    assert (workspace / "docs" / "roadmap.md").read_text(encoding="utf-8") == "road\n"
    assert (workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 2\n"
    assert (workspace / "agent_todo.md").read_text(encoding="utf-8") == "later\n"
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == shape_before
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""


async def test_github_provider_rebase_when_already_current(
    upstream: Upstream, tmp_path: Path
) -> None:
    """A base that has not moved completes with nothing disturbed."""
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_current"
    git_dir = settings.git_dirs_dir / "run_current.git"

    base_sha = await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")  # unstaged
    (workspace / "notes.md").write_text("staged note\n", encoding="utf-8")
    _workspace_git(git_dir, workspace, "add", "notes.md")  # staged
    shape_before = _workspace_git(git_dir, workspace, "status", "--porcelain")

    result = await provider.rebase(workspace, "owner/name")

    assert result.status == "complete"
    assert result.base_branch == "release"
    assert result.base_sha == base_sha
    assert result.head_sha == base_sha
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == shape_before
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "initial"
    ]
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""


async def test_github_provider_rebase_conflict_is_reported_and_resolvable(
    tmp_path: Path, upstream: Upstream
) -> None:
    """A conflicting upstream change is reported, never aborted or discarded.

    The stopped rebase stays in the workspace with both sides of the conflict
    in the files — resolvable there and continuable — and a second start
    reports the same conflict instead of restarting over it.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_conflict"
    git_dir = settings.git_dirs_dir / "run_conflict.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    committed_sha = (await provider.commit(workspace, "OpenFactory: change value"))[1]
    upstream_sha = upstream.advance(
        "release", "upstream: change value", {"app.py": "VALUE = 99\n"}
    )

    result = await provider.rebase(workspace, "owner/name")

    assert result.status == "conflict"
    assert result.base_branch == "release"
    assert result.base_sha == upstream_sha
    # The run branch itself has not moved: only the stopped replay has.
    assert result.head_sha == committed_sha
    assert result.conflicts == ["app.py"]
    assert "app.py" in result.output
    # Both sides of the conflict are in the workspace, where the implementer
    # can resolve them, and the rebase is left ready to continue.
    conflicted = (workspace / "app.py").read_text(encoding="utf-8")
    assert "<<<<<<<" in conflicted
    assert "VALUE = 99" in conflicted and "VALUE = 2" in conflicted
    assert "UU app.py" in _workspace_git(git_dir, workspace, "status", "--porcelain")
    assert _rebase_in_progress(git_dir)

    # Starting again does not restart over the stopped rebase: it reports it.
    again = await provider.rebase(workspace, "owner/name")
    assert again.status == "conflict"
    assert again.conflicts == ["app.py"]
    assert again.base_branch == "release"
    assert again.base_sha == upstream_sha
    assert (workspace / "app.py").read_text(encoding="utf-8") == conflicted

    # Resolving the files in the workspace and continuing finishes the move.
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    _workspace_git(git_dir, workspace, "add", "app.py")
    _workspace_git(
        git_dir, workspace, "-c", "core.editor=true", "rebase", "--continue"
    )
    assert not _rebase_in_progress(git_dir)
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "OpenFactory: change value",
        "upstream: change value",
        "initial",
    ]
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == ""


async def test_github_provider_rebase_reports_a_restore_conflict(
    tmp_path: Path, upstream: Upstream
) -> None:
    """Dirty work that collides with the moved base is reported, not clobbered.

    The rebase itself lands (nothing to replay), but restoring the snapshot
    conflicts: the workspace then carries both sides of the collision, the
    untracked work is back, and the snapshot is kept instead of discarded.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_restore"
    git_dir = settings.git_dirs_dir / "run_restore.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")  # unstaged
    (workspace / "agent_note.md").write_text("keep me\n", encoding="utf-8")  # untracked
    upstream_sha = upstream.advance(
        "release", "upstream: change value", {"app.py": "VALUE = 99\n"}
    )

    result = await provider.rebase(workspace, "owner/name")

    assert result.status == "conflict"
    assert result.base_branch == "release"
    assert result.base_sha == upstream_sha
    # The branch itself already moved; only the restore stopped.
    assert result.head_sha == upstream_sha
    assert result.conflicts == ["app.py"]
    assert "app.py" in result.output
    conflicted = (workspace / "app.py").read_text(encoding="utf-8")
    assert "<<<<<<<" in conflicted
    assert "VALUE = 99" in conflicted and "VALUE = 2" in conflicted
    assert (workspace / "agent_note.md").read_text(encoding="utf-8") == "keep me\n"
    assert "UU app.py" in _workspace_git(git_dir, workspace, "status", "--porcelain")
    # The snapshot stays stashed instead of being dropped, so no work is lost.
    assert _workspace_git(git_dir, workspace, "stash", "list")


async def test_fixture_provider_rebase_is_an_explicit_noop(tmp_path: Path) -> None:
    """A provider without an upstream answers `noop` instead of failing."""
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "db.sqlite",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        testing=True,
    )
    settings.ensure_dirs()
    provider = FixtureRepoProvider(settings)
    workspace = settings.workspaces_dir / "run_fixture"

    base_sha = await provider.prepare(workspace, None)
    result = await provider.rebase(workspace, None)

    assert result.status == "noop"
    assert result.head_sha == base_sha
    assert result.base_branch is None
    assert result.conflicts == []
    assert result.output
    # Nothing moved: the workspace is exactly the prepared checkout.
    assert await provider.diff(workspace, base_sha) == ("", [])


async def test_github_issue_tracker_files_issues(settings: Settings) -> None:
    """The plan workflow's tracker: POST /issues through the GitHub client."""
    from openfactory.connectors.issues import (
        GitHubIssueTracker,
        IssueTrackerError,
        get_issue_tracker,
        register_issue_tracker,
    )

    fake = FakeGitHub()
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))
    tracker = GitHubIssueTracker(settings, client=client)

    created = await tracker.create_issue(
        "owner/name",
        title="Add a report",
        body="**Cluster: reporting**\n\nGoal: a report",
        cluster="reporting",
    )
    assert created.number == 41
    assert created.url == "https://github.test/owner/name/issues/41"
    assert created.title == "Add a report"
    assert created.cluster == "reporting"
    assert fake.last_issue == {
        "title": "Add a report",
        "body": "**Cluster: reporting**\n\nGoal: a report",
    }

    # The registry resolves the configured tracker name.
    register_issue_tracker("github", lambda s: GitHubIssueTracker(s, client=client))
    assert get_issue_tracker(settings).name == "github"

    # Without a repository there is nowhere to file.
    with pytest.raises(IssueTrackerError):
        await tracker.create_issue(None, title="Add a report", body="Goal")
    with pytest.raises(IssueTrackerError):
        await tracker.create_issue("not-a-repo", title="Add a report", body="Goal")
