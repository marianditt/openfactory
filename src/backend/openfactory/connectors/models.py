"""Model connectors describe the upstream the backend's proxy forwards to.

A connector is the "source of models" — exactly like a repo connector is the
source of code. Swapping the connector changes where the backend's gateway
proxy (``proxy.py``) forwards sandboxed requests, while the aliases OpenCode
sees (`factory/implementer`, `factory/planner`, `factory/orchestrator`,
`factory/tester`, `factory/reviewer`) stay stable. Each agent rides its
own alias, so every agent can sit on a different upstream model.

Besides the stable aliases, every connector accepts a `switch/*` namespace
that passes any concrete model id from the connector's catalog straight
through. The backend can then switch an agent's model at runtime (persisted
in the database, see `store.set_agent_model`): the chosen id rides as
`switch/<model>` in the OpenCode provider's `modelID`, and the proxy rewrites
it to the raw model name before forwarding.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Protocol

import httpx

from ..config import Settings
from ..models import ModelPreflight


def upstream(settings: Settings) -> tuple[str, str | None, bool]:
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


# Virtual keys for agent sessions carry every stable alias and the switch
# namespace, so any model the operator picks for any agent stays reachable.
KEY_MODELS = ["implementer", "planner", "orchestrator", "tester", "reviewer", SWITCH_MODEL]


# OpenCode publishes the catalog its own CLI pages through (`opencode
# models`): a provider-keyed database whose providers carry the same base
# URLs the built-in connectors target. A provider's live `/models` listing
# can be a subset of that catalog (contributor and free-tier ids, freshly
# added models), so the picker merges both sources and leaves it to the
# per-model preflight — not the listing — to say whether a choice answers
# with the operator's key.
OPENCODE_MODELS_URL = "https://models.opencode.ai"
# The catalog is a public static file: a short timeout keeps an unreachable
# CDN from stalling the picker behind the live listing's own timeout.
OPENCODE_MODELS_TIMEOUT = 10.0


class ModelConnector(Protocol):
    name: str
    description: str


@dataclass
class OpenCodeZenConnector:
    """Route aliases to OpenCode Console's pay-as-you-go endpoint.

    Console serves every paid model over an OpenAI-compatible API; the proxy
    appends `/chat/completions` to the configured base URL, so the base ends
    in `/openai/v1`. The personal API key (`oc_sk_...`) is created in the
    Console.
    """

    name: str = "opencode-zen"
    description: str = "OpenCode Console pay-as-you-go (https://opencode.ai/inference)"
    # The preset the cockpit applies when this connector is selected: its
    # endpoint and default models per agent. `None` keeps the current values.
    # The judgment-class relay agents (tester, reviewer) follow the
    # implementer default; `switch_model_connector` applies it to each of
    # them. The planner and the orchestrator follow the cheaper planner
    # default.
    default_base_url: str | None = "https://opencode.ai/inference/openai/v1"
    default_implementer_model: str | None = "claude-opus-5"
    default_planner_model: str | None = "claude-haiku-5-5"


@dataclass
class OpenCodeGoConnector:
    """Route aliases to OpenCode Go's OpenAI-compatible endpoint.

    Go uses a different base URL and model IDs from Console, but the same
    personal API key. Go also requires a stable `x-opencode-session` header on
    every chat request, which the backend's proxy adds. Selecting this
    connector applies the Go base URL and the Go default implementer model.
    """

    name: str = "opencode-go"
    description: str = "OpenCode Go (https://opencode.ai/inference/go)"
    default_base_url: str | None = "https://opencode.ai/inference/go/openai/v1"
    default_implementer_model: str | None = "glm-5.3"
    # Go serves its own catalog, so the planner and the orchestrator follow
    # the verified Go model rather than the Console haiku default; the picker
    # can switch either per agent.
    default_planner_model: str | None = "glm-5.3"


SESSION_HEADER = "x-opencode-session"
# OpenCode Console routes and prompt-caches per conversation using this header;
# Go rejects chat requests without it. One stable id per deployment is enough
# for the single-job factory.
SESSION_ID = "ses_openfactory"


@dataclass
class OpenAICompatibleConnector:
    """Any OpenAI-compatible endpoint (vLLM, OpenRouter, an internal gateway)."""

    name: str = "openai-compatible"
    description: str = "Any OpenAI-compatible chat-completions endpoint"
    # Custom endpoints keep whatever base URL and models the operator set.
    default_base_url: str | None = None
    default_implementer_model: str | None = None
    default_planner_model: str | None = None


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


def _same_upstream(left: str, right: str) -> bool:
    """Whether two base URLs name the same upstream, slashes aside."""
    return left.strip().rstrip("/") == right.strip().rstrip("/")


def _provider_model_ids(provider: dict) -> list[str]:
    """The model ids one catalog provider defines.

    The catalog's exact shape drifts over time, so `models` is accepted as a
    mapping keyed by id or a list of `{id: ...}` entries; anything else yields
    nothing rather than an error — the live listing is the fallback, never the
    loser.
    """
    models = provider.get("models")
    ids: list[str] = []
    if isinstance(models, dict):
        for key, entry in models.items():
            identified = entry.get("id") if isinstance(entry, dict) else None
            if isinstance(identified, str) and identified:
                ids.append(identified)
            elif isinstance(key, str) and key:
                ids.append(key)
    elif isinstance(models, list):
        for entry in models:
            identified = entry.get("id") if isinstance(entry, dict) else None
            if isinstance(identified, str) and identified:
                ids.append(identified)
    return ids


def _catalog_model_ids(payload: object, base: str) -> list[str]:
    """The catalog's model ids for the provider serving `base`.

    Providers are matched by base URL — the one identity the connector and
    the catalog share. A catalog without the provider (a custom endpoint, a
    renamed upstream) contributes nothing; the live listing still stands.
    """
    providers: object = payload
    if isinstance(payload, dict):
        nested = payload.get("providers")
        if isinstance(nested, dict | list):
            providers = nested
    if isinstance(providers, dict):
        entries: list[object] = list(providers.values())
    elif isinstance(providers, list):
        entries = providers
    else:
        return []
    ids: list[str] = []
    for provider in entries:
        if not isinstance(provider, dict):
            continue
        url = provider.get("baseURL") or provider.get("base_url")
        if isinstance(url, str) and _same_upstream(url, base):
            ids.extend(_provider_model_ids(provider))
    return ids


async def _listed_models(
    base: str,
    key: str | None,
    session_header: bool,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """The connector's own `/models` listing, best effort."""
    headers: dict[str, str] = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session_header:
        headers[SESSION_HEADER] = SESSION_ID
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
    return sorted({str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")})


async def _published_models(
    base: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> list[str]:
    """OpenCode's published catalog for the provider at `base`, best effort.

    The catalog is public: no key, no session header. Any failure (missing
    catalog, unreachable CDN, drifting shape) yields an empty list and leaves
    the live listing in force.
    """
    try:
        async with httpx.AsyncClient(
            timeout=OPENCODE_MODELS_TIMEOUT, follow_redirects=True, transport=transport
        ) as client:
            response = await client.get(OPENCODE_MODELS_URL)
    except httpx.HTTPError:
        return []
    if response.status_code != 200:
        return []
    try:
        payload = response.json()
    except ValueError:
        return []
    return _catalog_model_ids(payload, base)


async def connector_models(
    settings: Settings,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """The concrete model ids the active connector offers, best effort.

    The union of two sources, sorted and unique, served to the cockpit's
    model picker:

    - the connector's live `/models` listing — what the endpoint itself
      advertises, and the only source for custom endpoints, whose upstreams
      OpenCode's catalog does not describe; and
    - OpenCode's published models catalog — the same database `opencode
      models` pages through — restricted to the provider whose base URL
      matches the connector's, because a provider's listing is often a
      subset of its catalog.

    The picker offers the union and lets the per-model preflight
    (`preflight_model`) decide whether a choice actually works with the
    operator's key. Any failure (missing key, unreachable endpoint or
    catalog) yields whatever the other source managed; callers fall back to
    the current model.
    """
    base, key, session_header = upstream(settings)
    if not settings.uses_opencode_connector:
        return await _listed_models(base, key, session_header, transport=transport)
    listing, catalog = await asyncio.gather(
        _listed_models(base, key, session_header, transport=transport),
        _published_models(base, transport=transport),
    )
    return sorted({*listing, *catalog})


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
    base, key, session_header = upstream(settings)
    headers: dict[str, str] = {}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session_header:
        headers[SESSION_HEADER] = SESSION_ID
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
            message=_response_detail(response) or f"the provider returned {response.status_code}",
        )
    return ModelPreflight(model=settings.model_connector, ok=True, reason="ok", message="ok")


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
    base, key, session_header = upstream(settings)
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session_header:
        headers[SESSION_HEADER] = SESSION_ID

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
        "isn't included" in lowered or "not included" in lowered or "not available" in lowered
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
