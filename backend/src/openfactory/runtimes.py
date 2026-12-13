"""Agent runtime providers.

A runtime is the coding-agent platform the factory drives (OpenCode, Claude
Code, …). It is distinct from:

- the **coding agent** (today the single predefined ``implementer``), and
- the **model** that agent runs on (a preset the operator may change).

OpenCode is the only available runtime today. Claude Code is listed so the
cockpit can show where the factory is going, but it is deliberately disabled
until a real integration exists.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import Settings


@dataclass(frozen=True)
class RuntimeProvider:
    name: str
    label: str
    description: str
    available: bool = True


RUNTIME_PROVIDERS: dict[str, RuntimeProvider] = {
    "opencode": RuntimeProvider(
        name="opencode",
        label="OpenCode",
        description="Sandboxed coding-agent runtime. Connect it with an OpenCode API key.",
    ),
    "claude-code": RuntimeProvider(
        name="claude-code",
        label="Claude Code",
        description="Anthropic's coding-agent runtime (coming soon).",
        available=False,
    ),
}


def get_runtime(name: str) -> RuntimeProvider:
    try:
        return RUNTIME_PROVIDERS[name]
    except KeyError as exc:
        choices = ", ".join(sorted(RUNTIME_PROVIDERS))
        raise ValueError(f"unknown agent runtime {name!r} (choose from {choices})") from exc


def runtime_options() -> list[RuntimeProvider]:
    return list(RUNTIME_PROVIDERS.values())


def runtime_secret_name(settings: Settings) -> str:
    """The .env variable that holds the runtime's model credential."""
    if settings.model_connector == "openai-compatible":
        return "OPENFACTORY_OPENAI_API_KEY"
    return "OPENCODE_API_KEY"


def runtime_credential(settings: Settings) -> str | None:
    if settings.model_connector == "openai-compatible":
        return settings.openai_api_key
    return settings.opencode_api_key


def runtime_connected(settings: Settings, name: str | None = None) -> bool:
    """Whether the selected runtime has a credential the factory can use.

    A custom, keyless model connector can opt out of the mandatory-key check;
    every built-in connector requires one.
    """
    provider = name or settings.agent_runtime
    if provider != "opencode":
        return False
    from .connectors.models import connector_requires_key

    # Local development and tests may run a keyless connector.
    if settings.testing:
        return True
    key = runtime_credential(settings)
    if not connector_requires_key(settings.model_connector):
        return True
    # Local endpoints may store a placeholder instead of a real secret.
    return bool(key and key != "")
