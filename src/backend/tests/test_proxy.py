"""The backend's model-gateway proxy: tokens in, provider keys out.

These tests pin the security contract of the LiteLLM replacement: a sandbox
holds only a per-run token, the upstream credential never crosses the
sandbox boundary, alias requests are rewritten to concrete models, and a
revoked or expired token stops working immediately.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from openfactory.config import Settings
from openfactory.proxy import resolve_model
from openfactory.proxy import router as proxy_router
from openfactory.store import Store
from openfactory.tokens import (
    GatewayKeyError,
    TokenBroker,
    parse_duration,
    token_hash,
)


def _settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        model_connector="opencode-go",
        zen_base_url="https://upstream.test/go/openai/v1",
        zen_implementer_model="glm-5.3",
        zen_planner_model="glm-5.3-flash",
        opencode_api_key="oc_secret_upstream_key",
        sandbox_virtual_keys=True,
        gateway_timeout=30,
    )
    defaults.update(overrides)
    return Settings(**defaults)


def _app(
    settings: Settings, store: Store, transport: httpx.AsyncBaseTransport
) -> tuple[FastAPI, httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(proxy_router)
    app.state.settings = settings
    app.state.store = store
    app.state.http = httpx.AsyncClient(transport=transport)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")
    return app, client


async def _broker(settings: Settings, store: Store) -> TokenBroker:
    return TokenBroker(settings, store)


async def test_missing_or_unknown_token_is_rejected(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    _, client = _app(settings, store, httpx.MockTransport(lambda _: httpx.Response(200)))

    response = await client.post(
        "/gateway/v1/chat/completions", json={"model": "implementer", "messages": []}
    )
    assert response.status_code == 401

    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": "Bearer ofk_unknown"},
        json={"model": "implementer", "messages": []},
    )
    assert response.status_code == 401
    await client.aclose()


async def test_valid_token_forwards_with_the_real_key_and_rewritten_model(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    seen: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen[request.url.path] = request
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"delta": "hi"}\n\n',
        )

    _, client = _app(settings, store, httpx.MockTransport(handler))
    broker = await _broker(settings, store)
    key = await broker.issue("run_1", "session", models=["implementer", "planner", "switch/*"])

    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {key.key}",
            "Content-Type": "application/json",
        },
        json={"model": "implementer", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.content == b'data: {"delta": "hi"}\n\n'
    request = seen["/go/openai/v1/chat/completions"]
    # The upstream credential is attached server-side; the sandbox only ever
    # held the per-run token.
    assert request.headers["Authorization"] == "Bearer oc_secret_upstream_key"
    assert request.headers["x-opencode-session"] == "ses_openfactory"
    import json as _json

    body = _json.loads(request.content)
    assert body["model"] == "glm-5.3"  # the implementer alias, resolved
    await client.aclose()


async def test_switch_models_ride_the_namespace_to_the_upstream(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    _, client = _app(settings, store, httpx.MockTransport(handler))
    broker = await _broker(settings, store)
    key = await broker.issue("run_1", "session", models=["implementer", "planner", "switch/*"])

    await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": f"Bearer {key.key}"},
        json={"model": "switch/kimi-k3", "messages": []},
    )
    assert bodies[0]["model"] == "kimi-k3"
    await client.aclose()


async def test_a_token_scoped_to_the_implementer_cannot_use_other_aliases(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    _, client = _app(settings, store, httpx.MockTransport(handler))
    broker = await _broker(settings, store)
    key = await broker.issue("run_1", "session", models=["implementer"])

    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": f"Bearer {key.key}"},
        json={"model": "planner", "messages": []},
    )
    assert response.status_code == 403
    assert calls == []  # never reached the upstream
    await client.aclose()


async def test_revoked_and_expired_tokens_stop_working(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    _, client = _app(settings, store, httpx.MockTransport(lambda _: httpx.Response(200)))
    broker = await _broker(settings, store)

    key = await broker.issue("run_1", "session", models=["implementer"])
    await broker.revoke(key)
    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": f"Bearer {key.key}"},
        json={"model": "implementer", "messages": []},
    )
    assert response.status_code == 401

    expired_token = "ofk_expired"
    await store.add_gateway_token(
        token_hash(expired_token),
        run_id="run_2",
        phase="session",
        models=["implementer"],
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": f"Bearer {expired_token}"},
        json={"model": "implementer", "messages": []},
    )
    assert response.status_code == 401
    # The expired row is prunable so the table does not grow forever.
    assert await store.prune_gateway_tokens() == 1
    await client.aclose()


async def test_get_models_passes_the_query_through(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    seen: dict[str, httpx.Request] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        query = (
            request.url.query.decode()
            if isinstance(request.url.query, bytes)
            else request.url.query
        )
        seen[request.url.path + "?" + query] = request
        return httpx.Response(200, json={"data": [{"id": "glm-5.3"}]})

    _, client = _app(settings, store, httpx.MockTransport(handler))
    broker = await _broker(settings, store)
    key = await broker.issue("run_1", "session", models=["implementer"])

    response = await client.get(
        "/gateway/v1/models?limit=5", headers={"Authorization": f"Bearer {key.key}"}
    )
    assert response.status_code == 200
    assert response.json() == {"data": [{"id": "glm-5.3"}]}
    assert "/go/openai/v1/models?limit=5" in seen
    await client.aclose()


async def test_upstream_auth_errors_pass_through(tmp_path: Path) -> None:
    """A rejected provider key must surface as-is so runs report it truthfully."""
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        return httpx.Response(
            401, json={"error": {"message": "Invalid API key", "type": "auth_error"}}
        )

    _, client = _app(settings, store, httpx.MockTransport(handler))
    broker = await _broker(settings, store)
    key = await broker.issue("run_1", "session", models=["implementer"])

    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": f"Bearer {key.key}"},
        json={"model": "implementer", "messages": []},
    )
    assert response.status_code == 401
    assert "Invalid API key" in response.text
    await client.aclose()


async def test_unreachable_upstream_reports_a_clear_502(tmp_path: Path) -> None:
    settings = _settings(tmp_path, zen_base_url="https://unreachable.test/v1")
    store = Store(tmp_path / "openfactory.db")
    await store.init()

    def handler(request: httpx.Request) -> httpx.Response:  # noqa: ARG001
        raise httpx.ConnectError("connection refused")

    _, client = _app(settings, store, httpx.MockTransport(handler))
    broker = await _broker(settings, store)
    key = await broker.issue("run_1", "session", models=["implementer"])

    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": f"Bearer {key.key}"},
        json={"model": "implementer", "messages": []},
    )
    assert response.status_code == 502
    assert "could not reach the model upstream" in response.text
    await client.aclose()


async def test_shared_static_token_when_per_run_tokens_are_off(tmp_path: Path) -> None:
    settings = _settings(tmp_path, sandbox_virtual_keys=False)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    _, client = _app(settings, store, httpx.MockTransport(lambda _: httpx.Response(200)))
    broker = await _broker(settings, store)

    first = await broker.issue("run_1", "session")
    second = await broker.issue("run_2", "session")
    assert first.key == second.key
    assert first.virtual is False
    assert first.expires_at is None

    # The shared token still authenticates to the proxy (unrestricted scope).
    response = await client.post(
        "/gateway/v1/chat/completions",
        headers={"Authorization": f"Bearer {first.key}"},
        json={"model": "switch/kimi-k3", "messages": []},
    )
    assert response.status_code == 200
    # Revoking it is a no-op: the shared token must survive run cleanup.
    await broker.revoke(first)
    assert await store.get_gateway_token(token_hash(first.key)) is not None
    await client.aclose()


async def test_the_store_never_sees_the_token_value(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    broker = await _broker(settings, store)
    key = await broker.issue("run_1", "session", models=["implementer"])

    # The token is retrievable only through its hash; a leaked database does
    # not contain usable credentials.
    assert await store.get_gateway_token(key.key) is None
    assert await store.get_gateway_token(token_hash(key.key)) is not None


def test_parse_duration() -> None:
    assert parse_duration("90s") == timedelta(seconds=90)
    assert parse_duration("2h") == timedelta(hours=2)
    assert parse_duration("1d") == timedelta(days=1)
    with pytest.raises(GatewayKeyError, match="TTL"):
        parse_duration("2x")
    with pytest.raises(GatewayKeyError, match="TTL"):
        parse_duration("-1h")
    with pytest.raises(GatewayKeyError, match="TTL"):
        parse_duration("h")


def test_resolve_model_rewrites_aliases() -> None:
    settings = Settings(_env_file=None, testing=True)
    assert resolve_model(settings, "implementer") == settings.implementer_model_id
    assert resolve_model(settings, "planner") == settings.planner_model_id
    assert resolve_model(settings, "orchestrator") == settings.orchestrator_model_id
    assert resolve_model(settings, "tester") == settings.tester_model_id
    assert resolve_model(settings, "reviewer") == settings.reviewer_model_id
    assert resolve_model(settings, "switch/kimi-k3") == "kimi-k3"
    assert resolve_model(settings, "glm-5.3") == "glm-5.3"
