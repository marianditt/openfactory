"""Short-lived LiteLLM virtual keys for sandboxed agent calls.

The sandbox never receives the master key. Each agent invocation gets a key
scoped to the two model aliases and a short TTL, and the backend revokes it
afterwards.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from ..config import Settings

logger = logging.getLogger(__name__)


class GatewayKeyError(RuntimeError):
    pass


@dataclass
class GatewayKey:
    key: str
    alias: str
    virtual: bool = True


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
        return self.settings.sandbox_virtual_keys and not self.settings.fake_agent

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.settings.litellm_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {self.settings.litellm_master_key}"},
            timeout=15.0,
            transport=self._transport,
        )

    async def issue(self, run_id: str, phase: str) -> GatewayKey:
        if not self.enabled:
            return GatewayKey(
                key=self.settings.litellm_master_key,
                alias="master-key (virtual keys disabled)",
                virtual=False,
            )
        alias = f"openfactory-{run_id}-{phase}"[:64]
        payload = {
            "models": ["coder", "planner"],
            "duration": self.settings.sandbox_virtual_key_ttl,
            "key_alias": alias,
            "metadata": {"run_id": run_id, "phase": phase},
        }
        try:
            async with self._client() as client:
                response = await client.post("/key/generate", json=payload)
        except httpx.HTTPError as exc:
            raise GatewayKeyError(f"could not reach the LiteLLM gateway: {exc}") from exc
        if response.status_code >= 400:
            raise GatewayKeyError(
                f"LiteLLM refused to issue a virtual key ({response.status_code}): "
                f"{response.text.strip()[:300]}"
            )
        try:
            key = response.json().get("key")
        except ValueError as exc:
            raise GatewayKeyError("LiteLLM returned a non-JSON key response") from exc
        if not key:
            raise GatewayKeyError("LiteLLM returned no key")
        return GatewayKey(key=str(key), alias=alias)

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
