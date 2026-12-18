"""Model connectors: presets, catalog fetches, and the preflight that proves
a model actually answers before it is saved.
"""

from __future__ import annotations

import json

import httpx
import pytest

from openfactory.config import Settings
from openfactory.connectors.models import (
    available_model_connectors,
    connector_models,
    connector_requires_key,
    get_model_connector,
    preflight_model,
    upstream,
)
from openfactory.manifest import Manifest, ModelsConfig
from openfactory.proxy import resolve_model


def connector_settings(**overrides: object) -> Settings:
    """Settings pointed at the connector under test, with per-test overrides."""
    return Settings(_env_file=None, **overrides)


def test_the_coder_alias_resolves_to_the_preset_default() -> None:
    """The coder alias maps to the preset default; switching rides switch/*."""
    # given the Go preset with a known coder model
    settings = connector_settings(zen_coder_model="glm-5.3")
    connector = get_model_connector("opencode-go")

    # then selecting the Go preset applies its endpoint and default models
    assert connector.default_base_url == "https://opencode.ai/inference/go/openai/v1"
    assert connector.default_coder_model == "glm-5.3"

    # and when the preset's default is applied, aliases resolve per connector
    settings.zen_coder_model = connector.default_coder_model
    assert resolve_model(settings, "coder") == "glm-5.3"
    assert resolve_model(settings, "switch/kimi-k3") == "kimi-k3"


async def test_the_catalog_fetch_lists_unique_models_sorted() -> None:
    # given an upstream that answers with a duplicated, unsorted catalog
    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(request.headers)
        return httpx.Response(
            200,
            json={"data": [{"id": "kimi-k3"}, {"id": "glm-5.3"}, {"id": "kimi-k3"}]},
        )

    settings = connector_settings(
        model_connector="opencode-go",
        zen_base_url="https://opencode.test/inference/go/openai/v1",
        opencode_api_key="sk-test",
    )

    # when the catalog is fetched
    models = await connector_models(settings, transport=httpx.MockTransport(handler))

    # then it is unique, sorted, and the request carried the session contract
    assert models == ["glm-5.3", "kimi-k3"]
    assert seen_headers.get("authorization") == "Bearer sk-test"
    assert seen_headers.get("x-opencode-session") == "ses_openfactory"


async def test_a_failed_catalog_fetch_reports_no_models() -> None:
    # given an upstream that answers 500
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    settings = connector_settings(
        model_connector="opencode-zen",
        zen_base_url="https://opencode.test/inference/openai/v1",
    )

    # when the catalog is fetched anyway
    # then the cockpit sees an empty catalog, not an error
    assert await connector_models(settings, transport=httpx.MockTransport(handler)) == []


async def test_a_preflight_sends_one_tiny_completion() -> None:
    # given an upstream that accepts completions
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    settings = connector_settings(
        model_connector="opencode-go",
        zen_base_url="https://opencode.test/inference/go/openai/v1",
        opencode_api_key="sk-test",
    )

    # when one model is preflighted
    result = await preflight_model(
        settings, "kimi-k3", transport=httpx.MockTransport(handler)
    )

    # then the probe was a single minimal chat completion over the connector
    assert result.ok is True
    assert result.reason == "ok"
    assert seen["url"] == "https://opencode.test/inference/go/openai/v1/chat/completions"
    headers = seen["headers"]
    assert headers["authorization"] == "Bearer sk-test"
    assert headers["x-opencode-session"] == "ses_openfactory"
    payload = seen["payload"]
    assert payload["model"] == "kimi-k3"
    assert payload["max_tokens"] == 8


@pytest.mark.parametrize(
    ("status_code", "payload", "reason", "fragment"),
    [
        (
            400,
            {"error": {"message": "Model big-pickle isn't included in OpenCode Go."}},
            "not_included",
            "isn't included",
        ),
        (
            429,
            {
                "error": {
                    "type": "FreeUsageLimitError",
                    "message": "Free usage limit reached.",
                }
            },
            "rate_limited",
            "Free usage limit",
        ),
        (401, {"error": {"message": "bad key"}}, "unauthorized", "bad key"),
        (404, {"error": {"message": "no such model"}}, "not_found", "no such model"),
        (500, {"error": {"message": "boom"}}, "error", "500: boom"),
    ],
)
async def test_a_preflight_classifies_each_provider_failure_its_own_way(
    status_code: int, payload: dict, reason: str, fragment: str
) -> None:
    # given an upstream that answers this failure
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=payload)

    settings = connector_settings(
        model_connector="opencode-go",
        zen_base_url="https://opencode.test/inference/go/openai/v1",
        opencode_api_key="sk-test",
    )

    # when the model is preflighted
    result = await preflight_model(
        settings, "big-pickle", transport=httpx.MockTransport(handler)
    )

    # then the failure carries its class and the provider's own words
    assert result.ok is False
    assert result.reason == reason
    assert fragment in result.message


async def test_a_preflight_reports_an_unreachable_endpoint() -> None:
    # given an upstream that refuses the connection
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    settings = connector_settings(
        model_connector="opencode-zen",
        zen_base_url="https://opencode.test/inference/openai/v1",
        opencode_api_key="sk-test",
    )

    # when the model is preflighted
    result = await preflight_model(
        settings, "big-pickle", transport=httpx.MockTransport(handler)
    )

    # then the failure says the endpoint was unreachable
    assert result.ok is False
    assert result.reason == "unreachable"
    assert "could not reach" in result.message


async def test_a_preflight_omits_auth_for_keyless_endpoints() -> None:
    # given a local, keyless OpenAI-compatible endpoint
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={"choices": []})

    settings = connector_settings(
        model_connector="openai-compatible",
        openai_base_url="http://localhost:11434/v1",
        openai_api_key=None,
    )

    # when the model is preflighted
    result = await preflight_model(
        settings, "qwen2.5-coder:7b", transport=httpx.MockTransport(handler)
    )

    # then it succeeded without any credential or session header
    assert result.ok is True
    assert "authorization" not in seen
    assert "x-opencode-session" not in seen


def test_the_go_connector_targets_inference_with_a_session_header() -> None:
    # given the Go preset
    settings = connector_settings(
        model_connector="opencode-go",
        zen_base_url="https://opencode.ai/inference/go/openai/v1",
        zen_coder_model="kimi-k3",
    )

    # when the upstream is resolved
    base, key, session_header = upstream(settings)

    # then requests ride the Go endpoint with the configured key, and the
    # stable session header attached server-side — Go rejects chat requests
    # without it.
    assert base == "https://opencode.ai/inference/go/openai/v1"
    assert key == settings.opencode_api_key
    assert session_header is True
    assert connector_requires_key("opencode-go") is True


def test_the_zen_connector_targets_console_inference() -> None:
    # given the Console preset
    settings = connector_settings(
        model_connector="opencode-zen",
        zen_base_url="https://opencode.ai/inference/openai/v1",
        zen_coder_model="claude-opus-5",
    )

    # when the upstream is resolved
    base, _, session_header = upstream(settings)

    # then it targets Console inference, per-conversation routed too
    assert base == "https://opencode.ai/inference/openai/v1"
    assert session_header is True


def test_the_retired_free_connector_upgrades_away() -> None:
    """The free tier is served to the OpenCode app only, so the connector
    cannot work through the gateway and is gone. Legacy values upgrade to
    Console."""
    # given the connector registry
    assert "opencode-free" not in available_model_connectors()

    # when a legacy config names the retired connector
    settings = connector_settings(model_connector="opencode-free")

    # then it upgrades to Console in settings and in the manifest alike
    assert settings.model_connector == "opencode-zen"
    manifest = Manifest(models=ModelsConfig(connector="opencode-free"))
    assert manifest.models.connector == "opencode-zen"
