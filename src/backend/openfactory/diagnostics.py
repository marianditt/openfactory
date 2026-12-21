"""Best-effort process diagnostics.

Structured records for factory-wide events (boots, startup reconciliation,
stale-run recovery, unhandled worker errors, memory pressure). They are
written to the same SQLite database as run events but deliberately never
influence control flow: a telemetry failure must not stop startup or change
a run's status.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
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


# ── process memory ─────────────────────────────────────────────────────────
#
# The host kernel's OOM killer picks the biggest process when memory runs
# out; in the field that was this backend mid-run. These helpers make the
# growth (and the host's shrinking headroom) visible in the diagnostics
# table before it becomes a kill.


def rss_kb() -> int | None:
    """This process's resident set size, in KiB, or ``None``."""
    try:
        for line in Path("/proc/self/status").read_text(encoding="utf-8").splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


def memavailable_kb() -> int | None:
    """The host's available memory estimate, in KiB, or ``None``."""
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


async def memory_sampler(
    store: Store,
    *,
    interval_seconds: float = 60.0,
    rss_step_kb: int = 131072,
    low_available_kb: int = 524288,
) -> None:
    """Sample this process and the host; record only material changes.

    One record when resident memory grows past ``rss_step_kb`` since the last
    record (a leak becomes a trail of growing numbers), and one when the
    host's available memory drops below ``low_available_kb`` — the two
    numbers that precede every kernel OOM kill. Strictly best effort: a
    failure to read or record is logged at debug and retried next tick. Runs
    until cancelled by the application shutdown.
    """
    recorded_rss = rss_kb() or 0
    low_notified = False
    while True:
        try:
            await asyncio.sleep(interval_seconds)
            current_rss = rss_kb()
            available = memavailable_kb()
            if current_rss is not None and current_rss - recorded_rss >= rss_step_kb:
                recorded_rss = current_rss
                await record(
                    store,
                    "backend.memory",
                    source="lifespan",
                    message="backend memory usage increased",
                    data={"rss_kb": current_rss, "memavailable_kb": available},
                )
            if available is not None:
                if available < low_available_kb and not low_notified:
                    low_notified = True
                    await record(
                        store,
                        "backend.memory",
                        level="warning",
                        source="lifespan",
                        message=(
                            "host memory is running low; the kernel OOM killer "
                            "may target the backend (the largest process)"
                        ),
                        data={"rss_kb": current_rss, "memavailable_kb": available},
                    )
                elif available >= low_available_kb * 2 and low_notified:
                    low_notified = False
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - the sampler must never disturb the loop
            logger.debug("memory sampling failed", exc_info=True)


# ── restart forensics ───────────────────────────────────────────────────────


async def unclean_restart_evidence() -> dict[str, Any] | None:
    """Best-effort Docker evidence that the previous instance died ungracefully.

    ``RestartCount`` is per container: a Compose recreate starts a fresh one
    at zero, and a deliberate stop does not restart it. Any count above zero
    at boot therefore means this container's previous process died on its
    own — a crash, a kill, or the host kernel's OOM killer — which is exactly
    the event that leaves runs behind as "backend restarted while the run
    was executing". ``None`` when Docker or the container id cannot be read
    (a dev backend outside a container); callers treat that as "unknown".
    """
    docker = shutil.which("docker")
    if docker is None:
        return None
    try:
        container = Path("/etc/hostname").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not container or container == "localhost":
        return None
    try:
        process = await asyncio.create_subprocess_exec(
            docker,
            "inspect",
            "--format",
            "{{.RestartCount}}",
            container,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(process.communicate(), timeout=10)
    except (OSError, TimeoutError):
        return None
    if process.returncode != 0:
        return None
    try:
        return {"restart_count": int(stdout.decode(errors="replace").strip() or "0")}
    except ValueError:
        return None
