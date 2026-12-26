"""The agents' only way out: a CONNECT proxy with a fixed list of hosts.

Agent containers sit on a network without a route to the internet. This proxy
listens there and tunnels TLS connections to the hosts the harnesses need. It
never decrypts anything, so logins and conversations stay between the harness
and its provider.
"""

from __future__ import annotations

import asyncio
import logging

from .harnesses import HARNESSES

logger = logging.getLogger(__name__)

PORT = 3128
ALLOWED_HOSTS = frozenset().union(*(harness.hosts for harness in HARNESSES.values()))
_TLS = "443"
_TIMEOUT = 30


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        async with asyncio.timeout(_TIMEOUT):
            head = await reader.readuntil(b"\r\n\r\n")
        method, _, rest = head.decode("latin1").partition(" ")
        host, _, port = rest.partition(" ")[0].rpartition(":")
        if method != "CONNECT" or host not in ALLOWED_HOSTS or port != _TLS:
            logger.warning("refused an agent connection to %s:%s", host[:200], port[:20])
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return
        async with asyncio.timeout(_TIMEOUT):
            upstream_reader, upstream_writer = await asyncio.open_connection(host, int(port))
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))
    except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
        logger.info("an agent connection ended early: %s", type(exc).__name__)
    finally:
        writer.close()


async def serve(host: str = "0.0.0.0", port: int = PORT) -> asyncio.Server:  # noqa: S104
    """Start the proxy; the caller closes the returned server."""
    return await asyncio.start_server(_handle, host, port)
