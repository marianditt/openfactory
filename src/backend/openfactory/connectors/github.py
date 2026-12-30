"""GitHub API client and repository-reference parsing.

The backend owns the token. It is used for the API and for backend-side git
operations only; job workspaces are cloned from a local mirror and never contain
credentials.
"""

from __future__ import annotations

import base64
import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from ..config import Settings

_GITHUB_HOSTS = {"github.com", "www.github.com"}
_OWNER = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
# The color the plan workflow's grouping labels get when the factory creates
# them: one calm, recognizable tone for every factory-drafted plan.
LABEL_COLOR = "0366d6"
# GitHub refuses label names longer than this; plan goal titles are not bound
# by the same limit, so the tracker derives a label that fits.
LABEL_MAX_LENGTH = 50


def grouping_label(name: str | None) -> str | None:
    """A deterministic, GitHub-safe label derived from a plan's goal title.

    Long titles keep a readable prefix plus a short hash of the full title, so
    distinct plans do not silently collapse onto the same label. Short titles
    pass through unchanged.
    """
    value = str(name or "").strip()
    if not value:
        return None
    if len(value) <= LABEL_MAX_LENGTH:
        return value
    suffix = "-" + hashlib.sha1(value.encode("utf-8")).hexdigest()[:8]
    return value[: LABEL_MAX_LENGTH - len(suffix)].rstrip() + suffix


def _error_detail(payload: Any, fallback: str) -> str:
    """GitHub's useful validation detail lives in `errors`, not `message`."""
    if not isinstance(payload, dict):
        return fallback
    parts: list[str] = []
    message = payload.get("message")
    if isinstance(message, str) and message:
        parts.append(message)
    parts += _field_errors(payload.get("errors"))
    return "; ".join(dict.fromkeys(parts)) or fallback


def _field_errors(errors: Any) -> list[str]:
    if not isinstance(errors, list):
        return []
    found: list[str] = []
    for error in errors:
        if not isinstance(error, dict):
            continue
        name = error.get("field")
        reason = error.get("message") or error.get("code")
        if reason:
            found.append(f"{name}: {reason}" if name else str(reason))
    return found


class GitHubError(RuntimeError):
    pass


def issue_number(value: str | None) -> str | None:
    """The issue number a reference names: `#123`, `123`, or an issue URL.

    One shared narrowing for every consumer — the dispatch validation, the
    provider's content pull, and the PR's closing reference — so they cannot
    drift on what counts as an issue reference.
    """
    if not value:
        return None
    match = re.search(r"(\d+)\s*$", value.strip())
    return match.group(1) if match else None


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
class _PullRequestDraft:
    title: str
    head: str
    base: str
    body: str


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


@dataclass
class IssueSummary:
    """One open issue of a repository, as the dispatch picker shows it.

    Deliberately title-grade: the issue's *content* is pulled separately — by
    the workflow, with the backend-owned token — when a selected issue
    actually runs, never handed out for a list.
    """

    number: int
    title: str = ""
    url: str = ""
    labels: list[str] = field(default_factory=list)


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
                f"unsupported GitHub host {parsed.host!r}; only github.com is supported"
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

    async def _send(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        """One authenticated request; returns the decoded JSON body."""
        try:
            async with self._client() as client:
                response = await client.request(method, path, json=json, params=params)
        except httpx.HTTPError as exc:
            raise GitHubError(f"GitHub request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text.strip()[:500]
            try:
                detail = _error_detail(response.json(), detail)
            except ValueError:
                pass
            raise GitHubError(
                f"GitHub API {method} {path} returned {response.status_code}: {detail[:500]}"
            )
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise GitHubError("GitHub returned a non-JSON response") from exc

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        value = await self._send(method, path, json=json, params=params)
        if not isinstance(value, dict):
            raise GitHubError("GitHub returned an unexpected response shape")
        return value

    async def _request_many(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> list[Any]:
        value = await self._send(method, path, params=params)
        if not isinstance(value, list):
            raise GitHubError("GitHub returned an unexpected response shape")
        return value

    async def default_branch(self, ref: RepoRef) -> str:
        repo = await self._request("GET", ref.api_path())
        return str(repo.get("default_branch") or "main")

    async def get_issue(self, ref: RepoRef, number: int) -> dict[str, Any]:
        return await self._request("GET", ref.api_path(f"/issues/{number}"))

    async def list_issues(self, ref: RepoRef, *, limit: int = 50) -> list[dict[str, Any]]:
        """The repository's open issues, newest first.

        GitHub's issues endpoint also answers with pull requests; a PR is not
        an issue to pick, so those entries are filtered out here.
        """
        items = await self._request_many(
            "GET",
            ref.api_path("/issues"),
            params={
                "state": "open",
                "sort": "created",
                "direction": "desc",
                "per_page": limit,
            },
        )
        return [
            item for item in items if isinstance(item, dict) and "pull_request" not in item
        ]

    async def create_issue(
        self,
        ref: RepoRef,
        *,
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = list(labels)
        created = await self._request("POST", ref.api_path("/issues"), json=payload)
        number = created.get("number")
        if not number:
            raise GitHubError("GitHub created the issue but returned no number")
        return created

    async def ensure_label(self, ref: RepoRef, name: str) -> dict[str, Any]:
        """The label, created when the repository does not have it yet.

        Filing an issue that names a missing label fails with 422, so the
        plan's grouping label is ensured before filing. A failed create retries
        the lookup once: a concurrent filing may have created it in between,
        and only that case is allowed to pass — any other error surfaces.
        """
        encoded = quote(str(name), safe="")
        try:
            return await self._request("GET", ref.api_path(f"/labels/{encoded}"))
        except GitHubError:
            pass
        try:
            return await self._request(
                "POST",
                ref.api_path("/labels"),
                json={"name": name, "color": LABEL_COLOR},
            )
        except GitHubError as create_error:
            try:
                return await self._request("GET", ref.api_path(f"/labels/{encoded}"))
            except GitHubError:
                raise create_error from None

    async def create_pull_request(self, ref: RepoRef, **fields: str) -> PullRequest:
        """Open a pull request; `fields` are `_PullRequestDraft`'s."""
        payload = await self._request(
            "POST",
            ref.api_path("/pulls"),
            json=asdict(_PullRequestDraft(**fields)),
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

    async def comment_on_pull_request(self, ref: RepoRef, number: int, text: str) -> None:
        # GitHub keeps a pull request's conversation under its issue number.
        await self._request(
            "POST", ref.api_path(f"/issues/{number}/comments"), json={"body": text}
        )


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
