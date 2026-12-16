"""Best-effort process diagnostics.

Structured records for factory-wide events (boots, startup reconciliation,
stale-run recovery, unhandled worker errors). They are written to the same
SQLite database as run events but deliberately never influence control flow:
a telemetry failure must not stop startup or change a run's status.
"""

from __future__ import annotations

import logging
from typing import Any

from .store import Store

logger = logging.getLogger(__name__)


async def record(
    store: Store,
    kind: str,
    *,
    level: str = "info",
    source: str | None = None,
    message: str | None = None,
    run_id: str | None = None,
    data: dict[str, Any] | None = None,
) -> None:
    """Append one diagnostic record; ignore any storage error."""
    try:
        await store.append_system_event(
            kind,
            level=level,
            source=source,
            message=message,
            run_id=run_id,
            data=data or {},
        )
    except Exception:  # noqa: BLE001 - diagnostics are strictly observational
        logger.debug("could not record diagnostic event %s", kind, exc_info=True)
