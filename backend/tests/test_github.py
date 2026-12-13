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


def _git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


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


@pytest.fixture
def remote_root(tmp_path: Path) -> Path:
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
    return remote


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "db.sqlite",
        checkpoints_path=tmp_path / "checkpoints.sqlite",
        workspaces_dir=tmp_path / "workspaces",
        git_dirs_dir=tmp_path / "gitdirs",
        mirrors_dir=tmp_path / "mirrors",
        github_token="test-token",
        github_git_url=f"file://{tmp_path / 'remotes'}",
        github_api_url="https://api.github.test",
        repo_default_branch="release",
    )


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
