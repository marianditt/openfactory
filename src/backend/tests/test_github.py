from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest

from openfactory.config import Settings
from openfactory.connectors.github import (
    LABEL_COLOR,
    LABEL_MAX_LENGTH,
    GitHubClient,
    GitHubError,
    PullRequest,
    git_auth_args,
    grouping_label,
    parse_repo_ref,
)
from openfactory.connectors.repos import DirectoryRepoProvider, GitError, GitHubRepoProvider
from openfactory.connectors.repos import _git as provider_git
from openfactory.testing import FixtureRepoProvider

REPO_ROOT = Path(__file__).resolve().parents[3]


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _workspace_git(git_dir: Path, workspace: Path, *args: str) -> str:
    """Git the way the backend runs it: explicit git dir and work tree.

    Scrub the ambient environment the way `connectors.repos._git` does —
    otherwise an inherited `GIT_EDITOR` overrides `-c core.editor=true` and
    `rebase --continue` cannot commit the resolved file.
    """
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
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(workspace),
            "GIT_TERMINAL_PROMPT": "0",
        },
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

    async def fake_exec(*argv: object, **kwargs: object):  # noqa: ARG001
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
        _git("push", "--quiet", str(self.remote), f"{branch}:{branch}", cwd=self.source)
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
        self.last_issues_params: dict = {}
        self.next_issue_number = 41
        self.labels: dict[str, dict] = {}
        self.last_label: dict = {}
        self.label_attempts: list[dict] = []
        # Injected failures: label creates 422, and a label that materializes
        # between the lookup and the create — the "lost the race" hook.
        self.fail_label_creates = False
        self.label_appears_after_lookup = False
        self.label_errors: list[dict] | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer test-token"
        path = request.url.path
        if request.method == "GET" and path == "/repos/owner/name":
            return httpx.Response(200, json={"default_branch": "main"})
        if request.method == "GET" and path.startswith("/repos/owner/name/labels/"):
            name = unquote(path.rsplit("/", 1)[1])
            if name in self.labels:
                return httpx.Response(200, json=self.labels[name])
            if self.label_appears_after_lookup:
                self.labels[name] = {"name": name, "color": "999999"}
            return httpx.Response(404, json={"message": "Not Found"})
        if request.method == "POST" and path == "/repos/owner/name/labels":
            payload = json.loads(request.content)
            self.label_attempts.append(payload)
            if self.fail_label_creates:
                body: dict = {"message": "Validation Failed"}
                if self.label_errors is not None:
                    body["errors"] = self.label_errors
                return httpx.Response(422, json=body)
            self.last_label = payload
            self.labels[payload["name"]] = payload
            return httpx.Response(201, json=payload)
        if request.method == "GET" and path == "/repos/owner/name/issues":
            # The dispatch picker's listing: two real issues, newest first,
            # and one pull request GitHub insists on mixing in.
            self.last_issues_params = dict(request.url.params)
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 12,
                        "title": "Stream the report API",
                        "body": "Chunked transfer for the report endpoint.",
                        "html_url": "https://github.test/owner/name/issues/12",
                        "labels": [{"name": "feature"}],
                    },
                    {
                        "number": 7,
                        "title": "A pull request is not an issue",
                        "html_url": "https://github.test/owner/name/pull/7",
                        "pull_request": {
                            "url": "https://api.github.test/repos/owner/name/pulls/7"
                        },
                    },
                    {
                        "number": 3,
                        "title": "Add pagination",
                        "html_url": "https://github.test/owner/name/issues/3",
                        "labels": [],
                    },
                ],
            )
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


async def test_the_picker_listing_is_open_issues_only(settings: Settings) -> None:
    """The dispatch picker sees open issues, never pull requests.

    The listing is title-grade: numbers, titles, urls, labels. The issue's
    content is deliberately absent — the workflow pulls it, with the
    backend-owned token, when a selected issue actually runs.
    """
    settings.ensure_dirs()
    fake = FakeGitHub()
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))
    provider = GitHubRepoProvider(settings, client=client)

    issues = await provider.list_open_issues("owner/name")

    # asked GitHub for the open issues, newest first
    assert fake.last_issues_params["state"] == "open"
    assert fake.last_issues_params["direction"] == "desc"
    # pull requests are not issues to pick
    assert [issue.number for issue in issues] == [12, 3]
    assert issues[0].title == "Stream the report API"
    assert issues[0].url == "https://github.test/owner/name/issues/12"
    assert issues[0].labels == ["feature"]
    assert issues[1].labels == []


async def test_issue_content_is_the_prompt_not_best_effort(settings: Settings) -> None:
    """A selected issue must load — its content is the run's whole prompt.

    The old context lookup swallowed failures; the prompt-grade pull raises,
    so a run dispatched from an issue never quietly degrades to the short
    task label.
    """
    settings.ensure_dirs()
    provider = _provider(settings)

    content = await provider.issue_content("owner/name", "#3")
    assert content.startswith("Issue #3: Add pagination")
    assert "Page the report API." in content
    assert "feature" in content

    with pytest.raises(GitError):  # an unknown issue fails the run, not the prompt
        await provider.issue_content("owner/name", "404")
    with pytest.raises(GitError):  # a reference without a number cannot be selected
        await provider.issue_content("owner/name", "not-a-number")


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

    issue = await provider.issue_content("owner/name", "3")
    assert issue.startswith("Issue #3: Add pagination")
    assert "Page the report API." in issue
    assert "feature" in issue

    # Even a planted `.git` inside the agent-owned work tree cannot redirect
    # the backend: it addresses the git dir explicitly on every invocation.
    (workspace / ".git").write_text("gitdir: /tmp/attacker.git", encoding="utf-8")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    branch, _sha = await provider.commit(workspace, "change value")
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


@pytest.mark.usefixtures("remote_root")
async def test_github_provider_reject_closes_pull_request(settings: Settings) -> None:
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


@pytest.mark.usefixtures("upstream")
async def test_github_provider_rebase_when_already_current(tmp_path: Path) -> None:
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


async def test_github_provider_continue_rebase_walks_sequential_conflicts(
    tmp_path: Path, upstream: Upstream
) -> None:
    """Each continue resolves one conflicted commit until the move lands.

    The run branch carries two commits that each collide with the moved
    base. Every continue stages the implementer's edits and replays on
    without an editor; the next collision is reported as just another
    resolvable stop. Completion restores the uncommitted work taken aside
    before the move, leaves no temporary Git state, and reports the
    rewritten head.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_seq"
    git_dir = settings.git_dirs_dir / "run_seq.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (await provider.commit(workspace, "OpenFactory: change value"))[1]
    (workspace / "notes.py").write_text("run note\n", encoding="utf-8")
    head_before = (await provider.commit(workspace, "OpenFactory: add note"))[1]
    # Uncommitted work rides the move and must come back exactly as it was.
    (workspace / "README.md").write_text("# Demo\n\nrun-local\n", encoding="utf-8")
    (workspace / "scratch").mkdir()
    (workspace / "scratch" / "todo.md").write_text("todo\n", encoding="utf-8")
    shape_before = _workspace_git(git_dir, workspace, "status", "--porcelain")

    upstream.advance("release", "upstream: change value", {"app.py": "VALUE = 99\n"})
    upstream_sha = upstream.advance(
        "release", "upstream: add its own note", {"notes.py": "upstream note\n"}
    )

    first_stop = await provider.rebase(workspace, "owner/name")
    assert first_stop.status == "conflict"
    assert first_stop.conflicts == ["app.py"]
    assert first_stop.head_sha == head_before  # the branch itself has not moved

    # Round one: ordinary text (a `=======` underline) is never mistaken for
    # an unresolved hunk; the real conflict is resolved in the files alone.
    (workspace / "app.py").write_text(
        "VALUE = 2\n\nNotes\n=======\nboth intents kept\n", encoding="utf-8"
    )
    second_stop = await provider.continue_rebase(workspace, "owner/name")

    assert second_stop.status == "conflict"
    assert second_stop.conflicts == ["notes.py"]
    assert second_stop.base_branch == "release"
    assert second_stop.base_sha == upstream_sha
    assert second_stop.head_sha == head_before
    assert _rebase_in_progress(git_dir)
    # The first commit's resolution was replayed; the pre-gate work is still
    # kept aside, waiting for the move to land.
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "OpenFactory: change value",
        "upstream: add its own note",
        "upstream: change value",
        "initial",
    ]
    assert _workspace_git(git_dir, workspace, "stash", "list")

    # Round two resolves the next commit's collision; the move then lands.
    (workspace / "notes.py").write_text(
        "run note + upstream note\n", encoding="utf-8"
    )
    done = await provider.continue_rebase(workspace, "owner/name")

    assert done.status == "complete"
    assert done.conflicts == []
    assert done.base_branch == "release"
    assert done.base_sha == upstream_sha
    assert done.head_sha == _workspace_git(git_dir, workspace, "rev-parse", "HEAD")
    assert done.head_sha not in {head_before, upstream_sha}
    # Both intents survive in the replayed history, in order.
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "OpenFactory: add note",
        "OpenFactory: change value",
        "upstream: add its own note",
        "upstream: change value",
        "initial",
    ]
    assert (workspace / "app.py").read_text(encoding="utf-8") == (
        "VALUE = 2\n\nNotes\n=======\nboth intents kept\n"
    )
    assert (workspace / "notes.py").read_text(encoding="utf-8") == (
        "run note + upstream note\n"
    )
    # ...and the uncommitted work is back exactly as it was.
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == shape_before
    assert (workspace / "README.md").read_text(encoding="utf-8") == (
        "# Demo\n\nrun-local\n"
    )
    assert (workspace / "scratch" / "todo.md").read_text(encoding="utf-8") == "todo\n"
    # No temporary state is left anywhere.
    assert not _rebase_in_progress(git_dir)
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""
    assert not (workspace / ".git").exists()
    assert "test-token" not in (git_dir / "config").read_text(encoding="utf-8")
    for path in workspace.rglob("*"):
        if path.is_file():
            assert "test-token" not in path.read_text(encoding="utf-8", errors="replace")


async def test_github_provider_continue_rebase_accepts_a_deletion(
    tmp_path: Path, upstream: Upstream
) -> None:
    """Deleting a conflicted file is a resolution the backend stages itself.

    The implementer never runs `git rm`: removing the file from the
    workspace is the whole resolution, and the continue records the
    deletion into the replayed commit.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_delete"
    git_dir = settings.git_dirs_dir / "run_delete.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    await provider.commit(workspace, "OpenFactory: change value")
    upstream_sha = upstream.advance(
        "release", "upstream: change value", {"app.py": "VALUE = 99\n"}
    )

    stop = await provider.rebase(workspace, "owner/name")
    assert stop.status == "conflict"
    assert stop.conflicts == ["app.py"]

    # The resolution is the file's removal — a plain file delete, nothing else.
    (workspace / "app.py").unlink()

    done = await provider.continue_rebase(workspace, "owner/name")

    assert done.status == "complete"
    assert done.base_branch == "release"
    assert done.base_sha == upstream_sha
    assert done.head_sha == _workspace_git(git_dir, workspace, "rev-parse", "HEAD")
    assert not (workspace / "app.py").exists()
    # The deletion was staged and committed: nothing tracked, nothing dirty.
    assert _workspace_git(git_dir, workspace, "ls-tree", "--name-only", "HEAD") == (
        "README.md"
    )
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == ""
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "OpenFactory: change value",
        "upstream: change value",
        "initial",
    ]
    assert not _rebase_in_progress(git_dir)
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""


async def test_github_provider_continue_rebase_refuses_leftover_markers(
    tmp_path: Path, upstream: Upstream
) -> None:
    """A resolution that still contains a whole conflict hunk is refused.

    The refusal is another structured conflict — never an error, never a
    commit — so the very same round can be finished once the markers are
    actually gone.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_markers"
    git_dir = settings.git_dirs_dir / "run_markers.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    committed_sha = (await provider.commit(workspace, "OpenFactory: change value"))[1]
    upstream_sha = upstream.advance(
        "release", "upstream: change value", {"app.py": "VALUE = 99\n"}
    )

    stop = await provider.rebase(workspace, "owner/name")
    assert stop.status == "conflict"
    assert stop.conflicts == ["app.py"]

    # A bogus "resolution": the whole hunk is still in the file.
    (workspace / "app.py").write_text(
        "<<<<<<< ours\nVALUE = 2\n=======\nVALUE = 99\n>>>>>>> theirs\n",
        encoding="utf-8",
    )
    refused = await provider.continue_rebase(workspace, "owner/name")

    assert refused.status == "conflict"
    assert refused.conflicts == ["app.py"]
    assert refused.base_branch == "release"
    assert refused.base_sha == upstream_sha
    # The run branch is where it was, and the refusal names the file.
    assert refused.head_sha == committed_sha
    assert "app.py" in refused.output
    # Nothing was staged or committed by the refusal: the rebase stays
    # exactly as resolvable as it was.
    assert "UU app.py" in _workspace_git(git_dir, workspace, "status", "--porcelain")
    assert _rebase_in_progress(git_dir)
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "upstream: change value",
        "initial",
    ]

    # Finishing the resolution lets the same continue land the move.
    (workspace / "app.py").write_text("VALUE = 2 and 99\n", encoding="utf-8")
    done = await provider.continue_rebase(workspace, "owner/name")

    assert done.status == "complete"
    assert done.head_sha == _workspace_git(git_dir, workspace, "rev-parse", "HEAD")
    assert done.head_sha != committed_sha  # the head was rewritten, not kept
    assert (workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 2 and 99\n"
    assert not _rebase_in_progress(git_dir)
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == ""


async def test_github_provider_rebase_resume_survives_a_backend_restart(
    tmp_path: Path, upstream: Upstream
) -> None:
    """A restarted backend resumes the on-disk move, never restarts it.

    Everything about the stopped move lives in the backend-owned git dir, so
    a brand-new provider — nothing in memory — reports the in-flight rebase
    instead of starting another, then continues it to the end from the
    implementer's file edits alone.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_restart"
    git_dir = settings.git_dirs_dir / "run_restart.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    committed_sha = (await provider.commit(workspace, "OpenFactory: change value"))[1]
    upstream_sha = upstream.advance(
        "release", "upstream: change value", {"app.py": "VALUE = 99\n"}
    )
    stopped = await provider.rebase(workspace, "owner/name")
    assert stopped.status == "conflict"

    # The "backend restart": a fresh provider instance with no memory of it.
    restarted = _provider(settings)

    # Re-entering rebase() resumes the stopped move — never starts another.
    again = await restarted.rebase(workspace, "owner/name")
    assert again.status == "conflict"
    assert again.conflicts == ["app.py"]
    assert again.head_sha == committed_sha
    assert "<<<<<<<" in (workspace / "app.py").read_text(encoding="utf-8")

    # The implementer edits files; the restarted backend finishes the move.
    (workspace / "app.py").write_text("VALUE = 2 and 99\n", encoding="utf-8")
    done = await restarted.continue_rebase(workspace, "owner/name")

    assert done.status == "complete"
    assert done.base_branch == "release"
    assert done.base_sha == upstream_sha
    assert done.head_sha == _workspace_git(git_dir, workspace, "rev-parse", "HEAD")
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "OpenFactory: change value",
        "upstream: change value",
        "initial",
    ]
    assert not _rebase_in_progress(git_dir)
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""
    assert not (workspace / ".git").exists()


async def test_github_provider_restore_conflict_resumes_after_a_restart(
    tmp_path: Path, upstream: Upstream
) -> None:
    """A half-done restoration is reported, resumed, and finished cleanly.

    The rebase landed but putting the pre-gate uncommitted work back
    collided. Re-entering rebase() must not stack a second move over the
    half-restored workspace; continuing stages only the implementer's merged
    entries, drops the spent snapshot, and leaves the untracked work exactly
    as it was.
    """
    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_restore_resume"
    git_dir = settings.git_dirs_dir / "run_restore_resume.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")  # unstaged
    (workspace / "agent_note.md").write_text("keep me\n", encoding="utf-8")  # untracked
    upstream_sha = upstream.advance(
        "release", "upstream: change value", {"app.py": "VALUE = 99\n"}
    )

    stop = await provider.rebase(workspace, "owner/name")
    assert stop.status == "conflict"  # the rebase landed; the restore collided
    assert stop.conflicts == ["app.py"]
    assert stop.head_sha == upstream_sha

    # A restarted backend reports the pending restoration instead of
    # starting a second move over the half-restored workspace.
    restarted = _provider(settings)
    again = await restarted.rebase(workspace, "owner/name")
    assert again.status == "conflict"
    assert again.conflicts == ["app.py"]
    assert again.head_sha == stop.head_sha
    assert "restoring" in again.output
    # The workspace was left exactly as the collision left it.
    assert "<<<<<<<" in (workspace / "app.py").read_text(encoding="utf-8")
    assert (workspace / "agent_note.md").read_text(encoding="utf-8") == "keep me\n"
    assert _workspace_git(git_dir, workspace, "stash", "list")

    # The implementer merges the file; the restarted backend finishes.
    (workspace / "app.py").write_text("VALUE = 2 and 99\n", encoding="utf-8")
    done = await restarted.continue_rebase(workspace, "owner/name")

    assert done.status == "complete"
    assert done.base_branch == "release"
    assert done.base_sha == upstream_sha
    assert done.head_sha == upstream_sha  # the branch had no commits of its own
    assert (workspace / "app.py").read_text(encoding="utf-8") == "VALUE = 2 and 99\n"
    assert (workspace / "agent_note.md").read_text(encoding="utf-8") == "keep me\n"
    # The snapshot is spent and dropped; the merged entry rides as staged
    # work and the untracked file keeps its untracked shape.
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""
    porcelain = _workspace_git(git_dir, workspace, "status", "--porcelain")
    assert "M  app.py" in porcelain
    assert "?? agent_note.md" in porcelain
    assert not _rebase_in_progress(git_dir)
    assert not (workspace / ".git").exists()


async def test_github_provider_continue_rebase_resumes_an_interrupted_start(
    tmp_path: Path, upstream: Upstream
) -> None:
    """A move interrupted before its replay began is redone, not duplicated.

    The crash window inside the start step — after the mirror refresh and
    the snapshot, before the replay — leaves the branch unrebased with its
    uncommitted work aside. A restarted backend recognizes it and runs the
    one move that never happened: the work goes back, the replay happens
    once, and no snapshot is stacked.
    """
    from openfactory.connectors.repos import _SNAPSHOT_MESSAGE

    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_interrupted"
    git_dir = settings.git_dirs_dir / "run_interrupted.git"
    mirror = settings.mirrors_dir / "owner--name.git"

    await provider.prepare(workspace, "owner/name")
    (workspace / "feature.py").write_text("FEATURE = 1\n", encoding="utf-8")
    await provider.commit(workspace, "OpenFactory: add feature")
    upstream_sha = upstream.advance(
        "release", "upstream: add guide", {"docs/guide.md": "guide\n"}
    )
    # Reproduce the interrupted start by hand: the move had refreshed the
    # mirror, fetched the moved base, and taken the uncommitted work aside
    # (with the provider's own snapshot message) — and never begun.
    _git("--git-dir", str(mirror), "remote", "update", "--prune")
    _workspace_git(git_dir, workspace, "fetch", "--quiet", "--prune", "origin")
    (workspace / "dirty.md").write_text("uncommitted\n", encoding="utf-8")
    _workspace_git(
        git_dir,
        workspace,
        "stash",
        "push",
        "--include-untracked",
        "-m",
        _SNAPSHOT_MESSAGE,
    )
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == ""

    done = await _provider(settings).continue_rebase(workspace, "owner/name")

    assert done.status == "complete"
    assert done.base_branch == "release"
    assert done.base_sha == upstream_sha
    assert done.head_sha == _workspace_git(git_dir, workspace, "rev-parse", "HEAD")
    # The replayed run commit sits once on the moved base…
    assert _workspace_git(git_dir, workspace, "log", "--format=%s").splitlines() == [
        "OpenFactory: add feature",
        "upstream: add guide",
        "initial",
    ]
    assert (workspace / "feature.py").read_text(encoding="utf-8") == "FEATURE = 1\n"
    assert (workspace / "docs" / "guide.md").read_text(encoding="utf-8") == "guide\n"
    # …and the interrupted move's uncommitted work came back with it.
    assert (workspace / "dirty.md").read_text(encoding="utf-8") == "uncommitted\n"
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""
    assert not _rebase_in_progress(git_dir)


async def test_github_provider_continue_rebase_restores_after_a_landed_move(
    tmp_path: Path, upstream: Upstream
) -> None:
    """A restart between a landed replay and its restore only restores.

    The replay had finished, but the work taken aside before it was never
    put back. Continuing recognizes the already-reached base and finishes
    exactly the missing step — no second rebase, nothing stacked.
    """
    from openfactory.connectors.repos import _SNAPSHOT_MESSAGE

    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_landed"
    git_dir = settings.git_dirs_dir / "run_landed.git"

    await provider.prepare(workspace, "owner/name")
    upstream.advance("release", "upstream: add guide", {"docs/guide.md": "guide\n"})
    landed = await provider.rebase(workspace, "owner/name")
    assert landed.status == "complete"  # nothing was dirty, so nothing was kept

    # Reproduce the crash window by hand: the pre-gate work was taken aside
    # (with the provider's own snapshot message) but never put back.
    (workspace / "dirty.md").write_text("uncommitted\n", encoding="utf-8")
    _workspace_git(
        git_dir,
        workspace,
        "stash",
        "push",
        "--include-untracked",
        "-m",
        _SNAPSHOT_MESSAGE,
    )
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == ""

    done = await _provider(settings).continue_rebase(workspace, "owner/name")

    assert done.status == "complete"
    assert done.head_sha == landed.head_sha  # no second rebase happened
    assert (workspace / "dirty.md").read_text(encoding="utf-8") == "uncommitted\n"
    assert _workspace_git(git_dir, workspace, "stash", "list") == ""
    assert _workspace_git(git_dir, workspace, "status", "--porcelain") == "?? dirty.md"
    assert not _rebase_in_progress(git_dir)


@pytest.mark.usefixtures("upstream")
async def test_github_provider_continue_rebase_without_an_operation(tmp_path: Path) -> None:
    """Continuing with nothing in flight is a loud caller error, not success."""
    from openfactory.connectors.repos import GitError

    settings = _run_settings(tmp_path, repo_default_branch="release")
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_quiet"

    await provider.prepare(workspace, "owner/name")
    with pytest.raises(GitError):
        await provider.continue_rebase(workspace, "owner/name")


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

    # The continuation answers the same explicit noop: a provider without
    # an upstream never stops a rebase, so there is nothing to continue.
    continued = await provider.continue_rebase(workspace, None)
    assert continued.status == "noop"
    assert continued.head_sha == base_sha
    assert continued.base_branch is None
    assert continued.conflicts == []
    assert continued.output
    assert await provider.diff(workspace, base_sha) == ("", [])


async def test_providers_export_a_commit_beside_the_running_work(tmp_path: Path) -> None:
    """The exported tree is the commit's; the run's files and index stay."""
    settings = Settings(
        _env_file=None,
        workspaces_dir=tmp_path / "workspaces",
        git_dirs_dir=tmp_path / "git-dirs",
    )
    source = tmp_path / "source"
    (source / "bin").mkdir(parents=True)
    (source / "app.py").write_text("OLD\n", encoding="utf-8")
    (source / "bin" / "tool").write_text("#!/bin/sh\n", encoding="utf-8")
    (source / "bin" / "tool").chmod(0o755)
    provider = DirectoryRepoProvider(settings, source)
    plain = settings.workspaces_dir / "plain"
    base = await provider.prepare(plain, None)
    # The GitHub provider keeps the git data outside the workspace.
    github = GitHubRepoProvider(settings)
    separate = settings.workspaces_dir / "separate"
    shutil.copytree(plain, separate)
    settings.git_dirs_dir.mkdir()
    (separate / ".git").rename(settings.git_dirs_dir / "separate.git")

    for index, (repo, workspace) in enumerate(((provider, plain), (github, separate))):
        (workspace / "app.py").write_text("NEW\n", encoding="utf-8")
        (workspace / "added.py").write_text("NEW\n", encoding="utf-8")
        await repo.commit(workspace, "change")
        target = tmp_path / f"export-{index}"
        target.mkdir()

        await repo.export_tree(workspace, base, target)

        files = {str(p.relative_to(target)) for p in target.rglob("*") if p.is_file()}
        assert {"app.py", "bin/tool"} <= files
        assert "added.py" not in files
        assert (target / "app.py").read_text(encoding="utf-8") == "OLD\n"
        assert os.access(target / "bin" / "tool", os.X_OK)
        assert (workspace / "app.py").read_text(encoding="utf-8") == "NEW\n"
        assert not await repo.has_uncommitted_changes(workspace)


@pytest.mark.usefixtures("upstream")
async def test_github_provider_has_uncommitted_changes(tmp_path: Path) -> None:
    settings = _run_settings(tmp_path)
    settings.ensure_dirs()
    provider = GitHubRepoProvider(settings)
    workspace = settings.workspaces_dir / "run_dirty"
    git_dir = settings.git_dirs_dir / "run_dirty.git"

    await provider.prepare(workspace, "owner/name")

    assert await provider.has_uncommitted_changes(workspace) is False
    (workspace / "notes.txt").write_text("dirty\n", encoding="utf-8")
    assert await provider.has_uncommitted_changes(workspace) is True

    # staged changes also count
    _workspace_git(git_dir, workspace, "add", "notes.txt")
    assert await provider.has_uncommitted_changes(workspace) is True


async def test_github_issue_tracker_files_issues(settings: Settings) -> None:
    """The plan workflow's tracker: ensure the grouping label, then POST /issues."""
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
        body="## Plan: Reporting for the demo app\n\n1. Add a report.",
        label="Reporting for the demo app",
    )
    assert created.number == 41
    assert created.url == "https://github.test/owner/name/issues/41"
    assert created.title == "Add a report"
    assert created.label == "Reporting for the demo app"
    # The label existed nowhere, so the tracker created it first — with the
    # factory's label color — and the issue creation then named it.
    assert fake.last_label == {
        "name": "Reporting for the demo app",
        "color": LABEL_COLOR,
    }
    assert fake.last_issue == {
        "title": "Add a report",
        "body": "## Plan: Reporting for the demo app\n\n1. Add a report.",
        "labels": ["Reporting for the demo app"],
    }

    # An existing label is reused as-is: no create call, the issue still
    # gets it — the plan's issues all share one label.
    fake.last_label = {}
    second = await tracker.create_issue(
        "owner/name",
        title="Cover it with a test",
        body="Scope",
        label="Reporting for the demo app",
    )
    assert second.label == "Reporting for the demo app"
    assert fake.last_label == {}
    assert fake.last_issue["labels"] == ["Reporting for the demo app"]

    # The registry resolves the configured tracker name.
    register_issue_tracker("github", lambda s: GitHubIssueTracker(s, client=client))
    assert get_issue_tracker(settings).name == "github"

    # Without a repository there is nowhere to file.
    with pytest.raises(IssueTrackerError):
        await tracker.create_issue(None, title="Add a report", body="Goal")
    with pytest.raises(IssueTrackerError):
        await tracker.create_issue("not-a-repo", title="Add a report", body="Goal")


def test_grouping_label_fits_github_name_limit() -> None:
    """Long plan titles get a short, stable suffix instead of a 422."""
    title = "Build the four-agent implement workflow on the opinionated src/test layout"
    label = grouping_label(title)
    assert label is not None
    assert len(label) <= LABEL_MAX_LENGTH
    assert label != title
    assert label.startswith("Build the four-agent implement workflow")
    assert grouping_label(title) == label  # deterministic across runs
    assert grouping_label(" Reporting for the demo app ") == "Reporting for the demo app"
    assert grouping_label(None) is None
    assert grouping_label("") is None


async def test_github_issue_tracker_truncates_long_plan_labels(settings: Settings) -> None:
    """The exact failure from the plan run: a 74-char goal title as a label."""
    from openfactory.connectors.issues import GitHubIssueTracker

    fake = FakeGitHub()
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))
    tracker = GitHubIssueTracker(settings, client=client)
    title = "Build the four-agent implement workflow on the opinionated src/test layout"

    created = await tracker.create_issue(
        "owner/name", title="Move the backend", body="Scope", label=title
    )

    assert created.number == 41
    assert created.label and len(created.label) <= LABEL_MAX_LENGTH
    assert fake.label_attempts == [{"name": created.label, "color": LABEL_COLOR}]
    assert fake.last_issue["labels"] == [created.label]
    assert created.label_warning is None


async def test_github_issue_tracker_files_issue_when_label_cannot_be_created(
    settings: Settings,
) -> None:
    """A label failure is a warning, not a reason to lose the filed issue."""
    from openfactory.connectors.issues import GitHubIssueTracker

    fake = FakeGitHub()
    fake.fail_label_creates = True
    fake.label_errors = [
        {
            "resource": "Label",
            "field": "name",
            "code": "custom",
            "message": "name is too long (maximum is 50 characters)",
        }
    ]
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))
    tracker = GitHubIssueTracker(settings, client=client)

    created = await tracker.create_issue(
        "owner/name",
        title="Move the backend",
        body="Scope",
        label="Build the four-agent implement workflow on the opinionated src/test layout",
    )

    assert created.number == 41
    assert created.url == "https://github.test/owner/name/issues/41"
    assert created.label is None
    assert created.label_warning and "name: name is too long" in created.label_warning
    assert "labels" not in fake.last_issue
    assert len(fake.label_attempts[0]["name"]) <= LABEL_MAX_LENGTH


async def test_github_ensure_label_survives_a_lost_race(settings: Settings) -> None:
    """A concurrent filing may create the label between the lookup and the
    create; the create fails, the retry finds it — not an error."""
    fake = FakeGitHub()
    fake.label_appears_after_lookup = True
    fake.fail_label_creates = True
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))

    await client.ensure_label(parse_repo_ref("owner/name"), "Reporting")


async def test_github_ensure_label_reports_uncreatable_labels(settings: Settings) -> None:
    """A label that stays missing after the create attempt is a real error:
    filing would fail with a confusing 422, so it surfaces here."""
    fake = FakeGitHub()
    fake.fail_label_creates = True
    client = GitHubClient(settings, transport=httpx.MockTransport(fake.handler))

    with pytest.raises(GitHubError, match="Validation Failed"):
        await client.ensure_label(parse_repo_ref("owner/name"), "Not creatable")


@pytest.mark.usefixtures("upstream", "remote_root")
async def test_commit_guard_rejects_an_oversized_change(tmp_path: Path) -> None:
    """A staged change beyond the size limits is refused, loudly.

    The gate works on throwaway copies, so this is the backstop against what
    the implementing agent itself leaves behind: a multi-megabyte blob must
    never ride into the branch on the back of a two-line fix.
    """
    settings = _run_settings(
        tmp_path,
        repo_default_branch="release",
        commit_max_file_bytes=512 * 1024,
    )
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_guard"
    git_dir = settings.git_dirs_dir / "run_guard.git"

    await provider.prepare(workspace, "owner/name")
    head_before = _workspace_git(git_dir, workspace, "rev-parse", "HEAD")

    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (workspace / "model.bin").write_bytes(b"\0" * (2 * 1024 * 1024))

    with pytest.raises(GitError) as excinfo:
        await provider.commit(workspace, "OpenFactory: change value")

    message = str(excinfo.value)
    assert "pre-commit guard" in message
    assert "model.bin" in message
    assert "512.0 KiB" in message
    # Refused means refused: nothing was committed.
    assert _workspace_git(git_dir, workspace, "rev-parse", "HEAD") == head_before


@pytest.mark.usefixtures("upstream", "remote_root")
async def test_commit_guard_rejects_a_file_count_explosion(tmp_path: Path) -> None:
    """A change staging far too many files is refused, with the paths listed."""
    settings = _run_settings(
        tmp_path,
        repo_default_branch="release",
        commit_max_files=2,
    )
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_guard_count"
    git_dir = settings.git_dirs_dir / "run_guard_count.git"

    await provider.prepare(workspace, "owner/name")
    head_before = _workspace_git(git_dir, workspace, "rev-parse", "HEAD")

    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    for index in range(4):
        (workspace / f"generated-{index}.txt").write_text(f"file {index}\n", encoding="utf-8")

    with pytest.raises(GitError) as excinfo:
        await provider.commit(workspace, "OpenFactory: change value")

    message = str(excinfo.value)
    assert "staged files exceed the limit of 2" in message
    assert "generated-0.txt" in message
    assert _workspace_git(git_dir, workspace, "rev-parse", "HEAD") == head_before


@pytest.mark.usefixtures("upstream", "remote_root")
async def test_commit_guard_can_be_disabled(tmp_path: Path) -> None:
    """Zero disables each limit; the same oversized change then commits."""
    settings = _run_settings(
        tmp_path,
        repo_default_branch="release",
        commit_max_file_bytes=0,
        commit_max_files=0,
        commit_max_total_bytes=0,
    )
    settings.ensure_dirs()
    provider = _provider(settings)
    workspace = settings.workspaces_dir / "run_guard_off"
    git_dir = settings.git_dirs_dir / "run_guard_off.git"

    await provider.prepare(workspace, "owner/name")
    head_before = _workspace_git(git_dir, workspace, "rev-parse", "HEAD")

    (workspace / "app.py").write_text("VALUE = 2\n", encoding="utf-8")
    (workspace / "model.bin").write_bytes(b"\0" * (2 * 1024 * 1024))

    branch, sha = await provider.commit(workspace, "OpenFactory: change value")

    assert sha != head_before
    assert branch.startswith("openfactory/")
