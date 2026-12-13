"""Model connectors render the LiteLLM gateway configuration.

A connector is the "source of models" — exactly like a repo connector is the
source of code. Swapping the connector changes where LiteLLM forwards requests,
while the aliases OpenCode sees (`factory/coder`, `factory/planner`) stay
stable. Each agent rides its own alias, so the implementer and the planner can
sit on different upstream models.

Besides the stable aliases, every connector renders a `switch/*` wildcard
entry that passes any concrete model id from the connector's catalog
straight through. The backend can then switch an agent's model at runtime
(persisted in the database, see `store.set_agent_model`): the chosen id rides
as `switch/<model>` in the OpenCode provider's `modelID`, and LiteLLM routes it
to the same upstream with the raw model name. Wildcard routing and
`["coder", "planner", "switch/*"]` key restrictions are verified LiteLLM
behavior.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx
import yaml

from ..config import Settings
from ..models import ModelPreflight


def _env_or_placeholder(name: str) -> str:
    # LiteLLM understands `os.environ/NAME`; an empty value at runtime is a
    # configuration error surfaced by the proxy, not by us.
    return f"os.environ/{name}"


def _qualify(model: str) -> str:
    """LiteLLM needs a provider prefix for OpenAI-compatible endpoints."""
    if "/" in model:
        return model
    return f"openai/{model}"


def _upstream(settings: Settings) -> tuple[str, str | None, bool]:
    """The base URL, key, and session-header requirement of the active connector."""
    if settings.uses_opencode_connector:
        return settings.zen_base_url, settings.opencode_api_key, True
    key = settings.openai_api_key
    # Local and keyless endpoints store a sentinel instead of a real secret.
    return settings.openai_base_url, None if key in {None, "", "not-needed"} else key, False


# The runtime-switch namespace: model ids sent as `switch/<model>` route through
# the wildcard entry to the connector's upstream with the raw `<model>` name.
SWITCH_MODEL = "switch/*"


def switch_model_id(model: str) -> str:
    """The gateway model name for a concrete, switched model id."""
    return f"switch/{model}"


# Virtual keys for agent sessions carry both stable aliases and the switch
# namespace, so any model the operator picks for either agent stays reachable.
KEY_MODELS = ["coder", "planner", SWITCH_MODEL]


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
    description: str = (
        "OpenCode Console pay-as-you-go (https://opencode.ai/inference) via LiteLLM"
    )
    # The preset the cockpit applies when this connector is selected: its
    # endpoint and default models per agent. `None` keeps the current values.
    default_base_url: str | None = "https://opencode.ai/inference/openai/v1"
    default_coder_model: str | None = "claude-opus-5"
    default_planner_model: str | None = "claude-haiku-5-5"

    def litellm_config(self, settings: Settings) -> dict[str, Any]:
        return _opencode_litellm_config(settings)


@dataclass
class OpenCodeGoConnector:
    """Route aliases to OpenCode Go's OpenAI-compatible endpoint.

    Go uses a different base URL and model IDs from Console, but the same
    personal API key. Go also requires a stable `x-opencode-session` header on
    every chat request, which this connector adds. Selecting this connector
    applies the Go base URL and the Go default coder model.
    """

    name: str = "opencode-go"
    description: str = "OpenCode Go (https://opencode.ai/inference/go) via LiteLLM"
    default_base_url: str | None = "https://opencode.ai/inference/go/openai/v1"
    default_coder_model: str | None = "glm-5.3"
    # Go serves its own catalog, so the planner follows the verified Go model
    # rather than the Console haiku default; the picker can switch it per agent.
    default_planner_model: str | None = "glm-5.3"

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
                # The planner's alias: a cheap-but-effective default, since
                # interviewing and drafting issues needs no flagship model.
                "model_name": "planner",
                "litellm_params": {
                    "model": _qualify(settings.zen_planner_model),
                    "api_base": settings.zen_base_url,
                    **params,
                },
            },
            {
                # Runtime model switching: any concrete model id rides the
                # `switch/` namespace to the same upstream.
                "model_name": SWITCH_MODEL,
                "litellm_params": {
                    "model": "openai/*",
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
    # Custom endpoints keep whatever base URL and models the operator set.
    default_base_url: str | None = None
    default_coder_model: str | None = None
    default_planner_model: str | None = None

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
                {
                    "model_name": SWITCH_MODEL,
                    "litellm_params": {
                        "model": "openai/*",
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


async def connector_models(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """The concrete model ids the active connector offers, best effort.

    The same listing the cockpit setup pages through, served to the cockpit's model
    picker. Any failure (missing key, unreachable endpoint) yields an empty
    list; callers fall back to the current model.
    """
    base, key, session_header = _upstream(settings)
    headers: dict[str, str] = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session_header:
        headers[_SESSION_HEADER] = _SESSION_ID
    try:
        async with httpx.AsyncClient(
            base_url=base.rstrip("/"),
            headers=headers,
            timeout=20.0,
            transport=transport,
        ) as client:
            response = await client.get("/models")
    except httpx.HTTPError:
        return []
    if response.status_code != 200:
        return []
    try:
        payload = response.json()
    except ValueError:
        return []
    items = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return []
    return sorted(
        {
            str(item["id"])
            for item in items
            if isinstance(item, dict) and item.get("id")
        }
    )


def _response_detail(response: httpx.Response) -> str:
    """The provider's own error message, flattened to a short string."""
    text = response.text.strip()
    try:
        payload = response.json()
    except ValueError:
        return text[:300] or response.reason_phrase
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("type") or text)[:300]
        if isinstance(error, str):
            return error[:300]
        return str(payload.get("message") or text)[:300]
    return text[:300]


async def validate_model_key(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 15.0,
) -> ModelPreflight:
    """Prove a runtime credential is accepted by the connector's endpoint.

    Listing models authenticates the key without spending balance or
    subscription usage, so connecting a runtime never depends on one preset
    model being billable: an OpenCode Go key connects fine even while the
    factory still points at the balance-billed Console preset. Whether a
    concrete model can serve a run stays the model picker's preflight
    (`preflight_model`), which reports the provider's own billing message.
    """
    base, key, session_header = _upstream(settings)
    headers: dict[str, str] = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session_header:
        headers[_SESSION_HEADER] = _SESSION_ID
    try:
        async with httpx.AsyncClient(
            base_url=base.rstrip("/"),
            headers=headers,
            timeout=timeout,
            transport=transport,
        ) as client:
            response = await client.get("/models")
    except httpx.HTTPError as exc:
        return ModelPreflight(
            model=settings.model_connector,
            ok=False,
            reason="unreachable",
            message=f"could not reach {base}: {exc}",
        )
    if response.status_code in {401, 403}:
        return ModelPreflight(
            model=settings.model_connector,
            ok=False,
            reason="unauthorized",
            message=_response_detail(response) or "the provider rejected the key",
        )
    if response.status_code != 200:
        return ModelPreflight(
            model=settings.model_connector,
            ok=False,
            reason="error",
            message=_response_detail(response)
            or f"the provider returned {response.status_code}",
        )
    return ModelPreflight(
        model=settings.model_connector, ok=True, reason="ok", message="ok"
    )


async def preflight_model(
    settings: Settings,
    model: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    timeout: float = 30.0,
) -> ModelPreflight:
    """Prove one model can serve a completion before an agent uses it.

    The same one-token check `openfactory doctor` runs, exposed to the
    cockpit's setup and model picker. It reports the provider's own message for
    entitlement failures (a model not included in the plan) and quota failures
    (an exhausted free allowance), so a switch cannot be saved when its first
    run would fail.
    """
    base, key, session_header = _upstream(settings)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session_header:
        headers[_SESSION_HEADER] = _SESSION_ID

    try:
        async with httpx.AsyncClient(
            base_url=base.rstrip("/"),
            headers=headers,
            timeout=timeout,
            transport=transport,
        ) as client:
            response = await client.post(
                "/chat/completions",
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "Reply with OK"}],
                    "max_tokens": 8,
                },
            )
    except httpx.HTTPError as exc:
        return ModelPreflight(
            model=model,
            ok=False,
            reason="unreachable",
            message=f"could not reach {base}: {exc}",
        )

    if response.status_code == 200:
        return ModelPreflight(
            model=model,
            ok=True,
            reason="ok",
            message=f"{model} answered from {base}",
        )

    detail = _response_detail(response)
    lowered = detail.lower()
    if response.status_code == 429:
        return ModelPreflight(
            model=model,
            ok=False,
            reason="rate_limited",
            message=f"the provider rate-limited the model: {detail}",
        )
    if response.status_code in {401, 403}:
        return ModelPreflight(
            model=model,
            ok=False,
            reason="unauthorized",
            message=f"the endpoint rejected the API key: {detail}",
        )
    if response.status_code == 404:
        return ModelPreflight(
            model=model,
            ok=False,
            reason="not_found",
            message=detail,
        )
    if response.status_code == 400 and (
        "isn't included" in lowered
        or "not included" in lowered
        or "not available" in lowered
    ):
        return ModelPreflight(
            model=model,
            ok=False,
            reason="not_included",
            message=detail,
        )
    return ModelPreflight(
        model=model,
        ok=False,
        reason="error",
        message=f"{response.status_code}: {detail}",
    )


def render_litellm_config(settings: Settings) -> str:
    connector = get_model_connector(settings.model_connector)
    return yaml.safe_dump(connector.litellm_config(settings), sort_keys=False)
