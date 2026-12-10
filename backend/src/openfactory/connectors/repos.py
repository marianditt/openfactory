"""Repository providers: where code comes from and where commits go.

Milestone 0 ships the fixture provider (a local template copied into the job
workspace). GitHub is stubbed here and implemented in Milestone 1, including a
credential-bearing backend mirror so the sandbox never sees a token.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Protocol

from ..config import Settings

GIT_IDENTITY = (
    "-c",
    "user.name=OpenFactory",
    "-c",
    "user.email=openfactory@localhost",
)


class GitError(RuntimeError):
    pass


async def _git(workspace: Path, *args: str) -> str:
    process = await asyncio.create_subprocess_exec(
        "git",
        *GIT_IDENTITY,
        *args,
        cwd=workspace,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(workspace / ".git-home"),
            "GIT_TERMINAL_PROMPT": "0",
        },
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        raise GitError(
            f"git {' '.join(args)} failed ({process.returncode}): "
            f"{stderr.decode(errors='replace').strip()}"
        )
    return stdout.decode(errors="replace").strip()


class RepoProvider(Protocol):
    name: str

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        """Create a clean checkout in `workspace`; return the base commit sha."""

    async def commit(self, workspace: Path, message: str) -> tuple[str, str]:
        """Stage and commit everything; return `(branch, sha)`."""

    async def diff(self, workspace: Path) -> tuple[str, list[str]]:
        """Return `(unified diff, changed file paths)` for the whole run."""


class FixtureRepoProvider:
    name = "fixture"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        source = self.settings.fixture_repo.resolve()
        if not source.is_dir():
            raise GitError(f"fixture repo not found: {source}")
        if workspace.exists():
            shutil.rmtree(workspace)
        workspace.mkdir(parents=True, exist_ok=True)

        if (source / ".git").is_dir():
            # Copy tracked content only, so the workspace starts without history.
            archive = await asyncio.create_subprocess_exec(
                "git",
                "-C",
                str(source),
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
            shutil.copytree(source, workspace, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".git"))

        await _git(workspace, "init", "-b", "main", "--quiet")
        exclude = workspace / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text(
            "opencode.json\nopencode.jsonc\n.opencode/\nAGENTS.md\n", encoding="utf-8"
        )
        await _git(workspace, "add", "-A")
        await _git(workspace, "commit", "--quiet", "-m", "Initial fixture state")
        return await _git(workspace, "rev-parse", "HEAD")

    async def commit(self, workspace: Path, message: str) -> tuple[str, str]:
        await _git(workspace, "add", "-A")
        await _git(workspace, "commit", "--quiet", "--allow-empty", "-m", message)
        branch = await _git(workspace, "rev-parse", "--abbrev-ref", "HEAD")
        sha = await _git(workspace, "rev-parse", "HEAD")
        return branch, sha

    async def diff(self, workspace: Path) -> tuple[str, list[str]]:
        base = await _git(workspace, "rev-list", "--max-parents=0", "HEAD")
        diff = await _git(workspace, "diff", "--no-color", base, "HEAD")
        names = await _git(workspace, "diff", "--name-only", base, "HEAD")
        files = [line for line in names.splitlines() if line.strip()]
        return diff, files


class GitHubRepoProvider:
    """Placeholder for Milestone 1.

    The real implementation clones from a backend-owned mirror (with the PAT) and
    the sandbox receives a credential-free checkout. The backend then fetches the
    job's commit and pushes it, so no token ever enters the sandbox.
    """

    name = "github"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _missing(self) -> GitError:
        return GitError(
            "GitHub connector is part of Milestone 1. "
            "Run with the fixture repo (repo omitted) for the local walking skeleton."
        )

    async def prepare(self, workspace: Path, repo_ref: str | None) -> str:
        raise self._missing()

    async def commit(self, workspace: Path, message: str) -> tuple[str, str]:
        raise self._missing()

    async def diff(self, workspace: Path) -> tuple[str, list[str]]:
        raise self._missing()


def get_repo_provider(settings: Settings, repo_ref: str | None) -> RepoProvider:
    if repo_ref and repo_ref not in {"fixture", "demo"}:
        return GitHubRepoProvider(settings)
    return FixtureRepoProvider(settings)
