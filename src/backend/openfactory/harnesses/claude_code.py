"""The Claude Code adapter.

Claude Code runs unmodified and signs in through its own login, so the account
talks to Anthropic directly and OpenFactory never sees the credential.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, ClassVar

from .base import (
    ACCOUNT,
    FACTORY,
    TOOLS_COMMAND,
    WORKSPACE,
    Access,
    Event,
    Limit,
    Model,
    ToolResult,
    ToolUse,
    Usage,
    expand_braces,
    json_object,
)

if TYPE_CHECKING:
    from ..config import Settings

VERSION = "2.1.358"
SETTINGS = "settings.json"
SERVERS = "mcp.json"
_LIMIT_STATUSES = (429, 529)

# Anthropic's terms do not let others redistribute Claude Code, so OpenFactory
# ships this recipe instead of an image: the user's own machine downloads the
# pinned release from Anthropic's npm package.
DOCKERFILE = f"""\
ARG BASE
FROM node:22-bookworm-slim AS fetch
RUN npm install -g --omit=dev @anthropic-ai/claude-code@{VERSION} \\
 && cp "$(readlink -f "$(command -v claude)")" /claude && chmod 755 /claude
FROM ${{BASE}} AS base
FROM gcr.io/distroless/base-debian12
LABEL openfactory.managed=true
COPY --from=base /etc/passwd /etc/group /etc/
COPY --from=base --chown=1000:1000 /account /account
COPY --from=base /usr/local/bin/factory-tools /usr/local/bin/factory-tools
COPY --from=fetch /claude /usr/local/bin/claude
WORKDIR /workspace
"""
_WINDOWS = {"five_hour": "5-hour limit", "seven_day": "Weekly limit"}


def _time(value: object) -> datetime | None:
    return datetime.fromtimestamp(value, UTC) if isinstance(value, int | float) else None


def _window_name(name: str) -> str:
    """The allowance window in the user's words."""
    return _WINDOWS.get(name) or name.replace("_", " ").capitalize()


def _of_type(blocks: list[dict], kind: str) -> list[dict]:
    return [block for block in blocks if block.get("type") == kind]


def _joined(blocks: list[dict], key: str) -> str:
    """The text every block carries under `key`, one per line."""
    return "\n".join(block[key] for block in blocks if isinstance(block.get(key), str))


def _blocks(content: object) -> list[dict]:
    """The parts of a message or of a tool's answer; plain text is one part."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [block for block in content or [] if isinstance(block, dict)]


def _tool_results(blocks: list[dict]) -> tuple[ToolResult, ...]:
    return tuple(
        ToolResult(
            id=str(block.get("tool_use_id") or ""),
            text=_joined(_blocks(block.get("content")), "text"),
            failed=bool(block.get("is_error")),
        )
        for block in _of_type(blocks, "tool_result")
    )


class ClaudeCode:
    name: ClassVar[str] = "claude-code"
    label: ClassVar[str] = "Claude"
    description: ClassVar[str] = "A Claude subscription or an Anthropic Console account."
    hosts: ClassVar[frozenset[str]] = frozenset({"api.anthropic.com", "platform.claude.com"})
    repo_files: ClassVar[frozenset[str]] = frozenset(
        {".claude", "CLAUDE.md", "CLAUDE.local.md", ".mcp.json"}
    )
    environment: ClassVar[dict[str, str]] = {
        "CLAUDE_CONFIG_DIR": ACCOUNT,
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
    }
    session_dir: ClassVar[str | None] = "projects"
    dockerfile: ClassVar[str | None] = DOCKERFILE
    login_methods: ClassVar[dict[str, list[str]]] = {
        "Claude subscription": ["claude", "auth", "login"],
        "Anthropic Console (pay as you go)": ["claude", "auth", "login", "--console"],
        "Single sign-on (SSO)": ["claude", "auth", "login", "--sso"],
    }
    logout_command: ClassVar[list[str]] = ["claude", "auth", "logout"]
    status_command: ClassVar[list[str]] = ["claude", "auth", "status"]

    def image(self, settings: Settings) -> str:
        # The recipe copies from the agent image, so a new one needs a rebuild.
        digest = hashlib.sha256(f"{DOCKERFILE}{settings.agent_image}".encode()).hexdigest()
        return f"openfactory-claude-code:{VERSION}-{digest[:12]}"

    def files(self, access: Access) -> dict[str, str]:
        allow = [f"Read(/{WORKSPACE}/**)", f"Edit(/{WORKSPACE}/{access.memory})"]
        if access.writes:
            allow.append(f"Edit(/{WORKSPACE}/**)")
        deny = [
            f"{tool}(/{place}/**)" for place in (ACCOUNT, "/proc") for tool in ("Read", "Edit")
        ]
        deny += [
            f"Edit(/{WORKSPACE}/{glob})"
            for pattern in access.hidden
            for glob in expand_braces(pattern)
        ]
        servers = {}
        if access.tools:
            allow += [self.tool_name(tool) for tool in access.tools]
            program, *arguments = TOOLS_COMMAND
            servers["factory"] = {"command": program, "args": arguments}
        return {
            # `dontAsk` refuses whatever is not allowed here.
            SETTINGS: json.dumps(
                {"permissions": {"defaultMode": "dontAsk", "allow": allow, "deny": deny}},
                indent=2,
            ),
            SERVERS: json.dumps({"mcpServers": servers}),
        }

    def tool_name(self, tool: str) -> str:
        return f"mcp__factory__{tool}"

    def command(self, *, model: str, session: str, prompt: str) -> list[str]:
        return [
            "claude", "-p", prompt,
            *(["--resume", session] if session else []),
            "--model", model,
            "--output-format", "stream-json", "--verbose",
            # Only the factory's settings and tools count, never a repository's.
            "--setting-sources", "",
            "--settings", f"{FACTORY}/{SETTINGS}",
            "--strict-mcp-config", "--mcp-config", f"{FACTORY}/{SERVERS}",
            "--disable-slash-commands",
            "--tools", "Read,Edit,Write,Glob,Grep",
            "--permission-prompts", "none",
        ]  # fmt: skip

    def forget_command(self, session: str) -> list[str] | None:  # noqa: ARG002
        return None  # conversations live with their run, see `session_dir`

    def read(self, line: str) -> Event:
        payload = json_object(line)
        return replace(self._event(payload), session=str(payload.get("session_id") or ""))

    def _event(self, payload: dict) -> Event:
        kind = payload.get("type")
        if kind == "rate_limit_event":
            return self._allowance(payload.get("rate_limit_info") or {})
        if kind not in ("assistant", "user"):
            return Event()
        blocks = _blocks((payload.get("message") or {}).get("content"))
        if kind == "user":
            return Event(results=_tool_results(blocks))
        text = _joined(blocks, "text")
        if payload.get("error"):
            return self._failure(payload, text)
        return self._message(blocks, text)

    def _message(self, blocks: list[dict], text: str) -> Event:
        thinking = _joined(_of_type(blocks, "thinking"), "thinking")
        tools = tuple(
            ToolUse(
                str(block.get("id") or ""), str(block.get("name") or "tool"), block.get("input") or {}
            )
            for block in _of_type(blocks, "tool_use")
        )
        return Event(text=text, thinking=thinking, tools=tools)

    def _failure(self, payload: dict, text: str) -> Event:
        return Event(
            error=text or str(payload["error"]),
            limit=Limit() if payload.get("api_error_status") in _LIMIT_STATUSES else None,
            signed_out=payload["error"] == "authentication_failed",
        )

    def _allowance(self, info: dict) -> Event:
        windows = info.get("unifiedWindows") or {}
        return Event(
            limit=Limit(_time(info.get("resetsAt"))) if info.get("status") == "rejected" else None,
            usage=tuple(
                Usage(_window_name(name), float(window["utilization"]), _time(window.get("resetsAt")))
                for name, window in windows.items()
                if isinstance(window, dict) and isinstance(window.get("utilization"), int | float)
            ),
        )

    def signed_in(self, returncode: int, output: str) -> bool:  # noqa: ARG002
        try:
            return bool(json.loads(output).get("loggedIn"))
        except (ValueError, AttributeError):
            return False

    def models_command(self) -> list[str] | None:
        return None

    def models(self, output: str) -> list[Model]:  # noqa: ARG002
        # The program resolves these names to the newest model of each family.
        return [Model("opus"), Model("sonnet"), Model("haiku")]
