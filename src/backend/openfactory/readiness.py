"""Runtime readiness for the background worker.

The worker must not claim a queued run while the factory is not usable: an
unactivated factory would burn the run on the first model call. This module
is a cheap, cached gate in front of run claiming. A run stays queued until
an AI account and a repository are connected. The gate never changes a run's status on its own; it only
decides when a queued run is safe to start.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from .config import Settings
from .setup import factory_readiness
from .store import Store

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


@dataclass
class _GateTiming:
    """How a `RuntimeReadiness` probes, and how often."""

    probe: ReadinessProbe | None = None
    settings_loader: Callable[[], Awaitable[Settings]] | None = None
    settle_seconds: float = 5.0
    cache_seconds: float = 2.0


class RuntimeReadiness:
    """Cached gate shared by the worker loop.

    ``settle_seconds`` keeps a briefly flapping state from being treated as
    ready on the first lucky poll; ``cache_seconds`` keeps a queue of runs
    from re-probing on every claim. Both are short enough to react quickly
    when the factory is activated.
    """

    def __init__(self, settings: Settings, store: Store, **options) -> None:
        """Keyword options are `_GateTiming`'s fields."""
        chosen = _GateTiming(**options)
        self.settings = settings
        self.store = store
        self.settings_loader = chosen.settings_loader
        self.probe: ReadinessProbe = chosen.probe or self._probe_services
        self.settle_seconds = chosen.settle_seconds
        self.cache_seconds = chosen.cache_seconds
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
        except Exception as exc:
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
        settings = await self.settings_loader() if self.settings_loader else self.settings
        readiness = await factory_readiness(settings, self.store)
        if readiness.ready:
            return Readiness(True)
        return Readiness(
            False,
            ("the factory is not activated (" + ", ".join(readiness.missing) + ")",),
        )


def always_ready() -> Callable[[], Awaitable[Readiness]]:
    """A probe for tests and gate-less callers."""

    async def probe() -> Readiness:
        return Readiness(True)

    return probe
