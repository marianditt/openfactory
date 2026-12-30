"""The OpenCode adapter."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, ClassVar

from .base import (
    ACCOUNT,
    FACTORY,
    TOOLS_COMMAND,
    Access,
    Event,
    Limit,
    Model,
    ToolUse,
    expand_braces,
    json_object,
)

if TYPE_CHECKING:
    from ..config import Settings

CONFIG = "opencode.json"
# The providers one OpenCode login covers: the free models and pay-as-you-go
# share the first, the Go subscription has its own.
PROVIDERS = ("opencode", "opencode-go")
FREE_MODEL_NOTE = (
    "Free model: the provider may keep prompts and answers, code included, "
    "and use them to improve its models."
)
_TOO_MANY_REQUESTS = 429
_OVERLOADED = 529
_UNAUTHORIZED = 401


def _part_event(kind: object, part: dict) -> Event | None:
    """What a message part says, or None when `kind` is not one."""
    if kind == "text":
        return Event(text=str(part.get("text") or ""))
    if kind == "reasoning":
        return Event(thinking=str(part.get("text") or ""))
    if kind != "tool_use":
        return None
    state = part.get("state")
    arguments = state.get("input") if isinstance(state, dict) else None
    tool = ToolUse(str(part.get("tool") or "tool"), arguments or {})
    return Event(tools=(tool,))


def _error_event(error: dict, payload: dict) -> Event:
    message = str(error.get("message") or "the model provider reported an error")
    status = error.get("status")
    limit = None
    if status in (_TOO_MANY_REQUESTS, _OVERLOADED):
        wait = error.get("retryAfterMs", payload.get("retryAfterMs"))
        limit = Limit(
            datetime.now(UTC) + timedelta(milliseconds=wait)
            if isinstance(wait, int | float) and wait > 0
            else None
        )
    return Event(error=message, limit=limit, signed_out=status == _UNAUTHORIZED)


class OpenCode:
    name: ClassVar[str] = "opencode"
    label: ClassVar[str] = "OpenCode"
    description: ClassVar[str] = "Free models, the Go subscription, and pay as you go."
    hosts: ClassVar[frozenset[str]] = frozenset({"opencode.ai", "models.opencode.ai"})
    repo_files: ClassVar[frozenset[str]] = frozenset(
        {".opencode", "opencode.json", "opencode.jsonc", "AGENTS.md"}
    )
    environment: ClassVar[dict[str, str]] = {
        "XDG_DATA_HOME": ACCOUNT,
        "OPENCODE_CONFIG": f"{FACTORY}/{CONFIG}",
        "OPENCODE_CONFIG_PROJECT_DISABLE": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
    }
    session_dir: ClassVar[str | None] = None
    dockerfile: ClassVar[str | None] = None
    login_methods: ClassVar[dict[str, list[str]]] = {
        "OpenCode": ["opencode", "auth", "login", "--standalone", "opencode"],
    }
    logout_command: ClassVar[list[str]] = ["opencode", "auth", "logout", "--standalone", "opencode"]
    status_command: ClassVar[list[str]] = [
        "opencode", "auth", "list", "--standalone", "--format", "json",
    ]  # fmt: skip

    def image(self, settings: Settings) -> str:
        return settings.agent_image

    def files(self, access: Access) -> dict[str, str]:
        allowed = ["read", "glob", "grep"]
        if access.writes:
            allowed.append("edit")
        allowed += [self.tool_name(tool) for tool in access.tools]
        # Everything is denied, then the few tools a role needs are allowed:
        # new releases bring new tools, and a list of denies would hand each of
        # them to the agents until someone noticed. The last match wins.
        rules = [("*", "*", "deny")]
        rules += [(action, "*", "allow") for action in allowed]
        rules += [
            ("external_directory", "*", "deny"),
            ("read", f"{ACCOUNT}/**", "deny"),
            ("read", "/proc/**", "deny"),
        ]
        rules += [
            ("edit", glob, "deny") for pattern in access.hidden for glob in expand_braces(pattern)
        ]
        rules.append(("edit", access.memory, "allow"))
        config: dict = {
            "$schema": "https://opencode.ai/config.json",
            "update": "disable",
            "share": "disabled",
            "permissions": [
                {"action": action, "resource": resource, "effect": effect}
                for action, resource, effect in rules
            ],
        }
        if access.tools:
            server = {"type": "local", "command": list(TOOLS_COMMAND)}
            config["mcp"] = {"servers": {"factory": server}}
        return {CONFIG: json.dumps(config, indent=2)}

    def tool_name(self, tool: str) -> str:
        return f"factory_{tool}"

    def command(self, *, model: str, session: str, prompt: str) -> list[str]:
        return [
            "opencode", "run", "--standalone", "--archived", "--auto", "--format", "json",
            *(["--session", session] if session else []), "--model", model, prompt,
        ]  # fmt: skip

    def forget_command(self, session: str) -> list[str] | None:
        return ["opencode", "session", "delete", "--standalone", session]

    def read(self, line: str) -> Event:
        payload = json_object(line)
        return replace(self._event(payload), session=str(payload.get("sessionID") or ""))

    def _event(self, payload: dict) -> Event:
        part = payload.get("part")
        if isinstance(part, dict):
            event = _part_event(payload.get("type"), part)
            if event is not None:
                return event
        error = payload.get("error")
        if payload.get("type") != "error" or not isinstance(error, dict):
            return Event()
        return _error_event(error, payload)

    def signed_in(self, returncode: int, output: str) -> bool:
        if returncode != 0:
            return False
        try:
            return bool(json.loads(output))
        except ValueError:
            return False

    def models_command(self) -> list[str] | None:
        return ["opencode", "models", "--standalone"]

    def models(self, output: str) -> list[Model]:
        found = []
        for line in output.splitlines():
            provider, _, model = line.strip().partition("/")
            if provider not in PROVIDERS or not model:
                continue
            free = provider == "opencode" and (model == "big-pickle" or model.endswith("-free"))
            found.append(Model(line.strip(), FREE_MODEL_NOTE if free else ""))
        return found
