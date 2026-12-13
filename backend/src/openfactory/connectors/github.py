"""GitHub API client and repository-reference parsing.

The backend owns the token. It is used for the API and for backend-side git
operations only; job workspaces are cloned from a local mirror and never contain
credentials.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass
from typing import Any

import httpx

from ..config import Settings

_GITHUB_HOSTS = {"github.com", "www.github.com"}
_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class GitHubError(RuntimeError):
    pass


@dataclass(frozen=True)
class RepoRef:
    owner: str
    name: str

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    def api_path(self, suffix: str = "") -> str:
        return f"/repos/{self.owner}/{self.name}{suffix}"


@dataclass
class PullRequest:
    number: int
    url: str
    state: str = "open"
    title: str = ""
    merge_commit_sha: str | None = None

    @property
    def merged(self) -> bool:
        return self.state == "merged"


def parse_repo_ref(value: str) -> RepoRef:
    """Accept `owner/name`, GitHub HTTPS URLs, and `git@github.com:owner/name`."""
    raw = value.strip()
    if not raw:
        raise GitHubError("repository reference is empty")
    if raw.startswith("git@"):
        _, _, path = raw.partition(":")
        raw = path
    elif "://" in raw:
        parsed = httpx.URL(raw)
        if parsed.host not in _GITHUB_HOSTS:
            raise GitHubError(
                f"unsupported GitHub host {parsed.host!r}; only github.com is supported in M1"
            )
        raw = parsed.path
    raw = raw.strip("/")
    if raw.endswith(".git"):
        raw = raw[:-4]
    parts = raw.split("/")
    if len(parts) != 2:
        raise GitHubError(f"expected a repository like 'owner/name', got {value!r}")
    owner, name = parts
    if not _OWNER.match(owner) or not _NAME.match(name):
        raise GitHubError(f"invalid GitHub repository reference {value!r}")
    return RepoRef(owner=owner, name=name)


def git_auth_args(token: str | None) -> list[str]:
    """Git args that pass a token without writing it into git config or a remote URL."""
    if not token:
        return []
    encoded = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return ["-c", f"http.extraHeader=Authorization: Basic {encoded}"]


class GitHubClient:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport

    @property
    def token(self) -> str:
        token = self.settings.github_token
        if not token:
            raise GitHubError(
                "GitHub token is not configured. Connect a repository in the "
                "cockpit setup, or set OPENFACTORY_GITHUB_TOKEN."
            )
        return token

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.settings.github_api_url.rstrip("/"),
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "openfactory",
            },
            timeout=30.0,
            transport=self._transport,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            async with self._client() as client:
                response = await client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text.strip()[:500]
            try:
                payload = response.json()
                detail = payload.get("message", detail)
            except ValueError:
                pass
            raise GitHubError(
                f"GitHub API {method} {path} returned {response.status_code}: {detail}"
            )
        if not response.content:
            return {}
        try:
            value = response.json()
        except ValueError as exc:
            raise GitHubError("GitHub returned a non-JSON response") from exc
        if not isinstance(value, dict):
            raise GitHubError("GitHub returned an unexpected response shape")
        return value

    async def default_branch(self, ref: RepoRef) -> str:
        repo = await self._request("GET", ref.api_path())
        return str(repo.get("default_branch") or "main")

    async def get_issue(self, ref: RepoRef, number: int) -> dict[str, Any]:
        return await self._request("GET", ref.api_path(f"/issues/{number}"))

    async def create_issue(
        self,
        ref: RepoRef,
        *,
        title: str,
        body: str,
    ) -> dict[str, Any]:
        payload = await self._request(
            "POST",
            ref.api_path("/issues"),
            json={"title": title, "body": body},
        )
        number = payload.get("number")
        if not number:
            raise GitHubError("GitHub created the issue but returned no number")
        return payload

    async def create_pull_request(
        self,
        ref: RepoRef,
        *,
        title: str,
        head: str,
        base: str,
        body: str,
    ) -> PullRequest:
        payload = await self._request(
            "POST",
            ref.api_path("/pulls"),
            json={"title": title, "head": head, "base": base, "body": body},
        )
        return _pull_request(payload)

    async def get_pull_request(self, ref: RepoRef, number: int) -> PullRequest:
        payload = await self._request("GET", ref.api_path(f"/pulls/{number}"))
        return _pull_request(payload)

    async def merge_pull_request(
        self,
        ref: RepoRef,
        number: int,
        *,
        merge_method: str,
        commit_title: str | None = None,
    ) -> str:
        payload = await self._request(
            "PUT",
            ref.api_path(f"/pulls/{number}/merge"),
            json={
                "merge_method": merge_method,
                "commit_title": commit_title,
            },
        )
        if not payload.get("merged"):
            raise GitHubError(str(payload.get("message") or "GitHub refused the merge"))
        return str(payload.get("sha") or "")

    async def close_pull_request(self, ref: RepoRef, number: int) -> PullRequest:
        """Close a pull request without merging it (rejection)."""
        payload = await self._request(
            "PATCH",
            ref.api_path(f"/pulls/{number}"),
            json={"state": "closed"},
        )
        return _pull_request(payload)


def _pull_request(payload: dict[str, Any]) -> PullRequest:
    number = int(payload.get("number") or 0)
    url = str(payload.get("html_url") or payload.get("url") or "")
    merged = bool(payload.get("merged")) or bool(payload.get("merged_at"))
    state = "merged" if merged else str(payload.get("state") or "open")
    return PullRequest(
        number=number,
        url=url,
        state=state,
        title=str(payload.get("title") or ""),
        merge_commit_sha=payload.get("merge_commit_sha"),
    )
