"""Model connectors render the LiteLLM gateway configuration.

A connector is the "source of models" — exactly like a repo connector is the
source of code. Swapping the connector changes where LiteLLM forwards requests,
while the aliases OpenCode sees (`factory/coder`, `factory/planner`) stay stable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import yaml

from ..config import Settings


def _env_or_placeholder(name: str) -> str:
    # LiteLLM understands `os.environ/NAME`; an empty value at runtime is a
    # configuration error surfaced by the proxy, not by us.
    return f"os.environ/{name}"


def _qualify(model: str) -> str:
    """LiteLLM needs a provider prefix for OpenAI-compatible endpoints."""
    if "/" in model:
        return model
    return f"openai/{model}"


class ModelConnector(Protocol):
    name: str
    description: str

    def litellm_config(self, settings: Settings) -> dict[str, Any]: ...


@dataclass
class OpenCodeZenConnector:
    """Route aliases to OpenCode Zen's OpenAI-compatible endpoint."""

    name: str = "opencode-zen"
    description: str = "OpenCode Zen (https://opencode.ai/zen) via LiteLLM"

    def litellm_config(self, settings: Settings) -> dict[str, Any]:
        return _opencode_litellm_config(settings)


@dataclass
class OpenCodeGoConnector:
    """Route aliases to OpenCode Go's OpenAI-compatible endpoint.

    Go uses a different base URL and model IDs from Zen, but the same personal
    API key. `openfactory init` sets the Go base URL and model defaults when this
    connector is selected.
    """

    name: str = "opencode-go"
    description: str = "OpenCode Go (https://opencode.ai/inference/go) via LiteLLM"

    def litellm_config(self, settings: Settings) -> dict[str, Any]:
        return _opencode_litellm_config(settings)


@dataclass
class OpenCodeFreeConnector:
    """Route aliases to OpenCode's keyless free models.

    Free models are served by the same OpenAI-compatible Zen endpoint but need
    no API key. They are rate-limited and meant for trying OpenFactory without a
    subscription; the guided setup verifies reachability and reports the quota.
    """

    name: str = "opencode-free"
    description: str = "OpenCode free models (no API key) via LiteLLM"

    def litellm_config(self, settings: Settings) -> dict[str, Any]:
        return _opencode_litellm_config(settings, keyless=True)


_KEYLESS_API_KEY = "not-needed"


def _opencode_litellm_config(
    settings: Settings, *, keyless: bool = False
) -> dict[str, Any]:
    # LiteLLM's openai provider refuses an empty key client-side, and sending a
    # placeholder makes OpenCode Zen reject the request as an invalid credential.
    # A placeholder satisfies the client, while the explicit empty Authorization
    # header keeps the keyless request actually keyless.
    params: dict[str, Any] = {"api_key": _env_or_placeholder("OPENCODE_API_KEY")}
    if keyless:
        params = {"api_key": _KEYLESS_API_KEY, "extra_headers": {"Authorization": ""}}
    return {
        "model_list": [
            {
                "model_name": "coder",
                "litellm_params": {
                    "model": _qualify(settings.zen_coder_model),
                    "api_base": settings.zen_base_url,
                    **params,
                },
            },
            {
                "model_name": "planner",
                "litellm_params": {
                    "model": _qualify(settings.zen_planner_model),
                    "api_base": settings.zen_base_url,
                    **params,
                },
            },
        ],
        "general_settings": {
            "master_key": _env_or_placeholder("LITELLM_MASTER_KEY"),
        },
        "litellm_settings": {
            "drop_params": True,
            "num_retries": 2,
            "request_timeout": 600,
        },
    }


@dataclass
class OpenAICompatibleConnector:
    """Any OpenAI-compatible endpoint (vLLM, OpenRouter, an internal gateway)."""

    name: str = "openai-compatible"
    description: str = "Any OpenAI-compatible chat-completions endpoint"

    def litellm_config(self, settings: Settings) -> dict[str, Any]:
        return {
            "model_list": [
                {
                    "model_name": "coder",
                    "litellm_params": {
                        "model": _qualify(settings.openai_coder_model),
                        "api_base": settings.openai_base_url,
                        "api_key": _env_or_placeholder("OPENFACTORY_OPENAI_API_KEY"),
                    },
                },
                {
                    "model_name": "planner",
                    "litellm_params": {
                        "model": _qualify(settings.openai_planner_model),
                        "api_base": settings.openai_base_url,
                        "api_key": _env_or_placeholder("OPENFACTORY_OPENAI_API_KEY"),
                    },
                },
            ],
            "general_settings": {
                "master_key": _env_or_placeholder("LITELLM_MASTER_KEY"),
            },
            "litellm_settings": {
                "drop_params": True,
                "num_retries": 2,
                "request_timeout": 600,
            },
        }


_CONNECTORS: dict[str, ModelConnector] = {
    connector.name: connector
    for connector in (
        OpenCodeZenConnector(),
        OpenCodeGoConnector(),
        OpenCodeFreeConnector(),
        OpenAICompatibleConnector(),
    )
}

KEYLESS_CONNECTORS = frozenset({"opencode-free"})


def connector_requires_key(name: str) -> bool:
    """Whether the connector needs a secret before it can serve a completion."""
    return name not in KEYLESS_CONNECTORS


def available_model_connectors() -> dict[str, ModelConnector]:
    return dict(_CONNECTORS)


def register_model_connector(connector: ModelConnector) -> None:
    """Register a built-in or plugin-provided model connector."""
    _CONNECTORS[connector.name] = connector


def get_model_connector(name: str) -> ModelConnector:
    try:
        return _CONNECTORS[name]
    except KeyError as exc:
        choices = ", ".join(sorted(_CONNECTORS))
        raise ValueError(f"unknown model connector {name!r} (choose from {choices})") from exc


def render_litellm_config(settings: Settings) -> str:
    connector = get_model_connector(settings.model_connector)
    return yaml.safe_dump(connector.litellm_config(settings), sort_keys=False)
