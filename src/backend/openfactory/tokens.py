"""Per-run gateway tokens for sandboxed agent calls.

The sandbox never receives the provider credential. Each agent session gets
a random bearer token scoped to the model aliases and a TTL; the backend's
forwarding proxy (``proxy.py``) accepts a request only while the token's
SHA-256 has a live row in the store, and swaps in the real upstream key
server-side. The token is revoked when the run closes its session.

When per-run tokens are disabled, a single non-expiring token is shared, so
the sandbox still never holds the provider credential.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .config import Settings
from .store import Store

logger = logging.getLogger(__name__)

_DURATION_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


class GatewayKeyError(RuntimeError):
    pass


def parse_duration(value: str) -> timedelta:
    """Parse a TTL like ``90s``, ``2h``, or ``1d`` into a timedelta."""
    text = value.strip().lower()
    unit = text[-1:]
    if unit not in _DURATION_UNITS:
        raise GatewayKeyError(f"invalid gateway token TTL {value!r} (use s, m, h, or d)")
    try:
        amount = int(text[:-1])
    except ValueError as exc:
        raise GatewayKeyError(f"invalid gateway token TTL {value!r}") from exc
    if amount <= 0:
        raise GatewayKeyError(f"gateway token TTL must be positive, got {value!r}")
    return timedelta(seconds=amount * _DURATION_UNITS[unit])


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class GatewayKey:
    """A gateway token the sandbox presents to the backend's proxy."""

    key: str
    alias: str
    virtual: bool = True
    expires_at: datetime | None = None


class TokenBroker:
    """Mint and revoke the per-run tokens the sandbox authenticates with."""

    def __init__(self, settings: Settings, store: Store | None = None) -> None:
        self.settings = settings
        self.store = store
        self._static: GatewayKey | None = None

    @property
    def enabled(self) -> bool:
        return self.settings.sandbox_virtual_keys and not self.settings.testing

    async def issue(
        self,
        run_id: str,
        phase: str,
        *,
        duration: str | None = None,
        models: list[str] | None = None,
    ) -> GatewayKey:
        """Mint a token scoped to the given model aliases.

        ``duration`` overrides the short default TTL, e.g. with
        ``settings.agent_key_ttl`` for tokens that live as long as a
        persistent agent session. ``models`` widens the scope (the stable
        ``coder``/``planner`` aliases plus the ``switch/*`` namespace for
        runtime model switching).
        """
        if not self.enabled:
            return await self._issue_static()
        if self.store is None:
            raise GatewayKeyError(
                "per-run gateway tokens need the store; the backend must wire "
                "one into the agent runtime"
            )
        expires = datetime.now(UTC) + parse_duration(
            duration or self.settings.sandbox_virtual_key_ttl
        )
        token = f"ofk_{secrets.token_urlsafe(32)}"
        alias = f"openfactory-{run_id}-{phase}"[:64]
        try:
            await self.store.add_gateway_token(
                token_hash(token),
                run_id=run_id,
                phase=phase,
                models=models or ["coder"],
                expires_at=expires,
            )
        except Exception as exc:  # noqa: BLE001 - surface as a run-level error
            raise GatewayKeyError(f"could not persist the gateway token: {exc}") from exc
        return GatewayKey(key=token, alias=alias, expires_at=expires)

    async def revoke(self, key: GatewayKey) -> None:
        if not key.virtual:
            return
        if self.store is None:
            return
        try:
            await self.store.delete_gateway_token(token_hash(key.key))
        except Exception:  # noqa: BLE001 - revocation is best effort
            logger.warning("could not revoke gateway token %s", key.alias, exc_info=True)

    async def _issue_static(self) -> GatewayKey:
        """The shared, non-expiring token used when per-run tokens are off.

        It is cached in memory and registered in the store so resumed sends
        after a backend restart keep working. The sandbox still never sees
        the provider credential: this token only unlocks the backend's proxy.
        """
        if self._static is not None:
            return self._static
        token = f"ofk_{secrets.token_urlsafe(32)}"
        self._static = GatewayKey(
            key=token,
            alias="static token (per-run tokens disabled)",
            virtual=False,
            expires_at=None,
        )
        if self.store is not None:
            try:
                await self.store.add_gateway_token(
                    token_hash(token),
                    run_id="",
                    phase="static",
                    models=[],
                    expires_at=None,
                )
            except Exception:  # noqa: BLE001 - the static token must never block a send
                logger.warning("could not persist the static gateway token", exc_info=True)
        return self._static
