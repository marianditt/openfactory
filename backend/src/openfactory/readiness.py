"""Runtime readiness for the background worker.

Compose ``depends_on`` only guards the *first* start of a container: if the
model gateway is later recreated or keeps restarting, the backend stays up and
the worker would hand a queued run straight to a gateway that is still warming
up. That is how the retries after an upgrade failed: the first could not mint a
gateway key, and the later ones reached OpenCode but lost the gateway mid-run
when it restarted again.

This module adds a cheap, cached gate in front of run claiming. A run stays
queued until the configured agent runtime is connected and the model gateway's
own readiness endpoint has been healthy for a short settle window. The gate
never changes a run's status on its own; it only decides when a queued run is
safe to start.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

import httpx

from .config import Settings
from .setup import factory_readiness

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Readiness:
    """The observed state; ``reasons`` are empty when the factory is ready."""

    ready: bool
    reasons: tuple[str, ...] = ()

    @property
    def message(self) -> str:
        return "; ".join(self.reasons)


class ReadinessProbe(Protocol):
    async def __call__(self) -> Readiness: ...


class RuntimeReadiness:
    """Cached gate shared by the worker loop.

    ``settle_seconds`` keeps a flapping gateway from being treated as ready on
    the first lucky poll; ``cache_seconds`` keeps a queue of runs from probing
    the gateway on every claim. Both are short enough to react quickly when a
    service recovers.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        probe: ReadinessProbe | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        settle_seconds: float = 5.0,
        cache_seconds: float = 2.0,
    ) -> None:
        self.settings = settings
        self.probe: ReadinessProbe = probe or self._probe_services
        self._transport = transport
        self.settle_seconds = settle_seconds
        self.cache_seconds = cache_seconds
        self._last: Readiness | None = None
        self._checked_at = 0.0
        self._ready_since: float | None = None

    async def check(self) -> Readiness:
        """Return the current readiness, probing at most every ``cache_seconds``."""
        loop = asyncio.get_running_loop()
        now = loop.time()
        if self._last is not None and now - self._checked_at < self.cache_seconds:
            return self._last

        try:
            observed = await self.probe()
        except Exception as exc:  # noqa: BLE001 - a broken probe must block runs, not kill the worker
            logger.warning("runtime readiness probe failed: %s", exc, exc_info=True)
            observed = Readiness(False, (f"readiness check failed ({exc.__class__.__name__})",))
        if observed.ready:
            if self._ready_since is None:
                self._ready_since = now
            stable = now - self._ready_since >= self.settle_seconds
        else:
            self._ready_since = None
            stable = False

        state = (
            observed
            if stable
            else Readiness(False, observed.reasons or ("services still settling",))
        )
        self._last = state
        self._checked_at = loop.time()
        return state

    async def _probe_services(self) -> Readiness:
        reasons: list[str] = []
        readiness = factory_readiness(self.settings)
        if not readiness.ready:
            reasons.append("the factory is not activated (" + ", ".join(readiness.missing) + ")")

        # Local test mode has no Compose gateway; production reaches it through
        # the same base URL the backend uses for virtual keys.
        if not self.settings.testing:
            reasons.extend(await self._probe_gateway())
        return Readiness(not reasons, tuple(reasons))

    async def _probe_gateway(self) -> tuple[str, ...]:
        url = f"{self.settings.litellm_base_url.rstrip('/')}/health/readiness"
        headers = {"Authorization": f"Bearer {self.settings.litellm_master_key}"}
        try:
            async with httpx.AsyncClient(timeout=3.0, transport=self._transport) as client:
                response = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            logger.debug("model gateway readiness probe failed", exc_info=True)
            return (f"the model gateway is unreachable ({exc.__class__.__name__})",)
        if response.status_code != 200:
            return (f"the model gateway is not ready (HTTP {response.status_code})",)
        return ()


def always_ready() -> Callable[[], Awaitable[Readiness]]:
    """A probe for tests and gate-less callers."""

    async def probe() -> Readiness:
        return Readiness(True)

    return probe
