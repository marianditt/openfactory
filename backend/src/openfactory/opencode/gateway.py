"""Short-lived LiteLLM virtual keys for sandboxed agent calls.

The sandbox never receives the master key. Each agent invocation gets a key
scoped to the coder model alias and a short TTL, and the backend revokes it
afterwards. Persistent sessions use one longer-lived key per instance
(``settings.agent_key_ttl``) that is revoked when the run closes the session.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from ..config import Settings

logger = logging.getLogger(__name__)


def _parse_expires_at(value: object) -> datetime | None:
    """Parse LiteLLM's `expires_at` defensively; None means "unknown"."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    return None


class GatewayKeyError(RuntimeError):
    pass


@dataclass
class GatewayKey:
    key: str
    alias: str
    virtual: bool = True
    expires_at: datetime | None = None


class GatewayKeyManager:
    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return self.settings.sandbox_virtual_keys and not self.settings.testing

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.settings.litellm_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {self.settings.litellm_master_key}"},
            timeout=15.0,
            transport=self._transport,
        )

    async def issue(
        self,
        run_id: str,
        phase: str,
        *,
        duration: str | None = None,
        models: list[str] | None = None,
    ) -> GatewayKey:
        """Mint a virtual key scoped to the given model names.

        ``duration`` overrides the short per-invocation TTL, e.g. with
        ``settings.agent_key_ttl`` for keys that live as long as a persistent
        agent session. ``models`` widens the scope (the stable ``coder`` alias
        plus the ``switch/*`` namespace for runtime model switching).
        """
        if not self.enabled:
            return GatewayKey(
                key=self.settings.litellm_master_key,
                alias="master-key (virtual keys disabled)",
                virtual=False,
            )
        alias = f"openfactory-{run_id}-{phase}"[:64]
        payload = {
            "models": models or ["coder"],
            "duration": duration or self.settings.sandbox_virtual_key_ttl,
            "key_alias": alias,
            "metadata": {"run_id": run_id, "phase": phase},
        }
        try:
            async with self._client() as client:
                response = await client.post("/key/generate", json=payload)
        except httpx.HTTPError as exc:
            raise GatewayKeyError(
                "could not reach the LiteLLM gateway "
                f"({self.settings.litellm_base_url}): {exc}. "
                "Is the `litellm` service running and healthy? "
                "Try `openfactory status` / `docker compose ... ps` and "
                "`openfactory up` to reconcile the stack."
            ) from exc
        if response.status_code >= 400:
            raise GatewayKeyError(
                f"LiteLLM refused to issue a virtual key ({response.status_code}): "
                f"{response.text.strip()[:300]}"
            )
        try:
            body = response.json()
            key = body.get("key")
        except ValueError as exc:
            raise GatewayKeyError("LiteLLM returned a non-JSON key response") from exc
        if not key:
            raise GatewayKeyError("LiteLLM returned no key")
        return GatewayKey(
            key=str(key),
            alias=alias,
            expires_at=_parse_expires_at(body.get("expires_at")),
        )

    async def revoke(self, key: GatewayKey) -> None:
        if not key.virtual:
            return
        try:
            async with self._client() as client:
                response = await client.post("/key/delete", json={"keys": [key.key]})
            if response.status_code >= 400:
                logger.warning(
                    "could not revoke LiteLLM key %s (%s)", key.alias, response.status_code
                )
        except httpx.HTTPError:
            logger.warning("could not revoke LiteLLM key %s", key.alias, exc_info=True)
