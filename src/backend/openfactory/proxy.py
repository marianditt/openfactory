"""The backend's model-gateway proxy: sandbox tokens in, provider keys out.

Every sandboxed agent call passes through here. The sandbox presents a
per-run gateway token (``tokens.py``); this proxy validates it, rewrites the
stable model aliases (one per agent: ``implementer``, ``planner``, ``orchestrator``, ``tester``,
``reviewer``/``switch/*``) to the concrete upstream model, attaches the real
provider credential and the connector's session header, and streams the
response back. The provider key never crosses the sandbox boundary — the
token is the only secret the sandbox holds, and it is only useful against
this process.

This replaces the previous LiteLLM sidecar: one fewer container, one fewer
database, and no second proxy hop in front of the provider's own gateway.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .config import Settings, settings_for
from .connectors.models import SESSION_HEADER, SESSION_ID, SWITCH_MODEL, upstream
from .store import Store
from .tokens import token_hash

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/gateway")

# Hop-by-hop and length headers that describe the proxy connection, not the
# upstream payload; recomputed by StreamingResponse.
_STRIP_RESPONSE_HEADERS = {
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
}


def _unauthorized(detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"error": {"message": detail, "type": "invalid_gateway_token"}},
    )


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


async def _resolve_token(request: Request) -> dict | None:
    """The live token row for the request, or ``None`` (401)."""
    store: Store | None = getattr(request.app.state, "store", None)
    if store is None:
        return None
    token = _bearer(request)
    if not token:
        return None
    row = await store.get_gateway_token(token_hash(token))
    if row is None:
        return None
    expires = row.get("expires_at")
    if expires is not None and expires <= datetime.now(UTC):
        return None
    return row


def _allowed(model: str, allowed_models: list[str]) -> bool:
    """Whether the token's scope covers this model alias.

    An empty list is the unrestricted static token (per-run tokens off).
    """
    if not allowed_models:
        return True
    if model in allowed_models:
        return True
    return model.startswith("switch/") and SWITCH_MODEL in allowed_models


def resolve_model(settings: Settings, model: str) -> str:
    """Rewrite a stable alias to the concrete upstream model id."""
    if model == "implementer":
        return settings.implementer_model_id
    if model == "planner":
        return settings.planner_model_id
    if model == "orchestrator":
        return settings.orchestrator_model_id
    if model == "tester":
        return settings.tester_model_id
    if model == "reviewer":
        return settings.reviewer_model_id
    if model.startswith("switch/"):
        return model[len("switch/") :]
    return model


def _upstream_headers(settings: Settings, content_type: str | None) -> dict[str, str]:
    _base, key, session_header = upstream(settings)
    headers: dict[str, str] = {}
    if content_type:
        headers["Content-Type"] = content_type
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if session_header:
        headers[SESSION_HEADER] = SESSION_ID
    return headers


def _client_for(request: Request) -> tuple[httpx.AsyncClient, bool]:
    """The shared lifespan client, or a throwaway one (lifespan-less tests)."""
    client = getattr(request.app.state, "http", None)
    if client is not None:
        return client, False
    return httpx.AsyncClient(), True


@router.api_route("/v1/{path:path}", methods=["GET", "POST", "DELETE"], response_model=None)
async def forward(path: str, request: Request) -> JSONResponse | StreamingResponse:
    settings: Settings = await settings_for(request)
    row = await _resolve_token(request)
    if row is None:
        return _unauthorized(
            "the gateway token is missing, revoked, or expired; the backend "
            "re-mints it when the run continues"
        )

    body = b""
    if request.method == "POST":
        body = await request.body()
        if path.rstrip("/").endswith("chat/completions"):
            rewritten, error = _rewrite_model(settings, body, row["models"])
            if error is not None:
                return error
            body = rewritten

    base, _, _ = upstream(settings)
    url = f"{base.rstrip('/')}/{path}"
    if request.url.query:
        url = f"{url}?{request.url.query}"
    headers = _upstream_headers(settings, request.headers.get("content-type") if body else None)
    client, owns_client = _client_for(request)
    timeout = httpx.Timeout(float(settings.gateway_timeout), connect=15.0)
    try:
        upstream_request = client.build_request(
            request.method, url, headers=headers, content=body or None, timeout=timeout
        )
        response = await client.send(upstream_request, stream=True)
    except httpx.HTTPError as exc:
        if owns_client:
            await client.aclose()
        logger.warning("gateway proxy could not reach %s: %s", base, exc)
        return JSONResponse(
            status_code=502,
            content={
                "error": {
                    "message": (
                        f"could not reach the model upstream ({base}): {exc}. "
                        "Check the model connector settings and try again."
                    ),
                    "type": "upstream_unreachable",
                }
            },
        )

    async def relay() -> AsyncIterator[bytes]:
        try:
            if response.is_stream_consumed:
                # A transport that already buffered the body (a mock, an
                # in-process upstream) hands us the bytes, not a stream.
                yield response.content
                return
            async for chunk in response.aiter_raw():
                yield chunk
        finally:
            await response.aclose()
            if owns_client:
                await client.aclose()

    passthrough = {
        name: value
        for name, value in response.headers.items()
        if name.lower() not in _STRIP_RESPONSE_HEADERS
    }
    return StreamingResponse(relay(), status_code=response.status_code, headers=passthrough)


def _rewrite_model(
    settings: Settings, body: bytes, allowed_models: list[str]
) -> tuple[bytes, JSONResponse | None]:
    """Swap the alias for the concrete model, enforcing the token's scope."""
    try:
        payload = json.loads(body)
    except ValueError:
        return body, None  # not JSON: forward untouched
    if not isinstance(payload, dict) or "model" not in payload:
        return body, None
    model = str(payload.get("model") or "")
    if not _allowed(model, allowed_models):
        return body, JSONResponse(
            status_code=403,
            content={
                "error": {
                    "message": (f"the gateway token is not scoped for model {model!r}"),
                    "type": "model_not_allowed",
                }
            },
        )
    payload["model"] = resolve_model(settings, model)
    return json.dumps(payload).encode("utf-8"), None


__all__ = [
    "resolve_model",
    "router",
]
