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
    """Route aliases to OpenCode Console's pay-as-you-go endpoint.

    Console serves every paid model over an OpenAI-compatible API; LiteLLM
    appends `/chat/completions` to the configured base URL, so the base ends in
    `/openai/v1`. The personal API key (`oc_sk_...`) is created in the Console.
    """

    name: str = "opencode-zen"
    description: str = "OpenCode Console pay-as-you-go (https://opencode.ai/inference) via LiteLLM"

    def litellm_config(self, settings: Settings) -> dict[str, Any]:
        return _opencode_litellm_config(settings)


@dataclass
class OpenCodeGoConnector:
    """Route aliases to OpenCode Go's OpenAI-compatible endpoint.

    Go uses a different base URL and model IDs from Console, but the same
    personal API key. Go also requires a stable `x-opencode-session` header on
    every chat request, which this connector adds. `openfactory init` sets the
    Go base URL and model defaults when this connector is selected.
    """

    name: str = "opencode-go"
    description: str = "OpenCode Go (https://opencode.ai/inference/go) via LiteLLM"

    def litellm_config(self, settings: Settings) -> dict[str, Any]:
        return _opencode_litellm_config(settings, session=True)


_SESSION_HEADER = "x-opencode-session"
# OpenCode Console routes and prompt-caches per conversation using this header;
# Go rejects chat requests without it. One stable id per deployment is enough
# for the single-job factory.
_SESSION_ID = "ses_openfactory"


def _opencode_litellm_config(
    settings: Settings, *, session: bool = False
) -> dict[str, Any]:
    params: dict[str, Any] = {"api_key": _env_or_placeholder("OPENCODE_API_KEY")}
    if session:
        params["extra_headers"] = {_SESSION_HEADER: _SESSION_ID}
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
        OpenAICompatibleConnector(),
    )
}

# No built-in connector is keyless anymore (OpenCode's free tier is app-only).
# Plugin connectors can register here to opt out of the mandatory-key checks.
KEYLESS_CONNECTORS = frozenset()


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
