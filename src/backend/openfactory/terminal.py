"""The sign-in window: one harness's login command in a browser terminal.

The bytes only pass through. Nothing here logs or stores them, because what
the user types and reads during a sign-in is a secret.
"""

from __future__ import annotations

import asyncio
import fcntl
import os
import pty
import shutil
import struct
import termios
from urllib.parse import urlsplit

from fastapi import WebSocket, WebSocketDisconnect
from starlette.requests import HTTPConnection

from .accounts import AccountError, Accounts
from .sandbox import SandboxError

# Long enough to find a password and confirm on another device.
_TIMEOUT = 15 * 60
_POLICY_VIOLATION = 1008


def same_origin(connection: HTTPConnection) -> bool:
    """Whether the page asking is the factory's own.

    Browsers let any website open a socket or send a simple request to any
    host, so without this check a foreign page could act for whoever visits it.
    """
    origin = urlsplit(connection.headers.get("origin", "")).hostname
    return origin is not None and origin == connection.url.hostname


def _resize(descriptor: int, columns: object, rows: object) -> None:
    if (
        isinstance(columns, int)
        and isinstance(rows, int)
        and 0 < columns < 1000
        and 0 < rows < 1000
    ):
        fcntl.ioctl(descriptor, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))


async def _show(descriptor: int, websocket: WebSocket) -> None:
    """Send what the program prints until it ends."""
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    loop.add_reader(descriptor, ready.set)
    try:
        while True:
            await ready.wait()
            ready.clear()
            try:
                data = os.read(descriptor, 65536)
            except BlockingIOError:
                continue
            except OSError:  # how Linux reports that the program has ended
                return
            if not data:
                return
            await websocket.send_bytes(data)
            # More may be waiting already, which raises no new signal.
            ready.set()
    finally:
        loop.remove_reader(descriptor)


class _Window:
    """What the user does in the browser, from the first moment to the last.

    The server stops listening to a browser whose messages wait unread, takes
    it for gone, and ends the connection. So they are read during the long
    preparation as well.
    """

    def __init__(self, websocket: WebSocket) -> None:
        self._websocket = websocket
        self._descriptor: int | None = None
        self._size: tuple[object, object] | None = None

    def attach(self, descriptor: int | None) -> None:
        """Connect the keyboard and the window's size to a program."""
        self._descriptor = descriptor
        if descriptor is not None and self._size:
            _resize(descriptor, *self._size)

    async def follow(self) -> None:
        """Pass on what the user does until the window closes."""
        while True:
            message = await self._websocket.receive_json()
            if not isinstance(message, dict):
                continue
            if "columns" in message:
                self._size = (message["columns"], message.get("rows"))
                if self._descriptor is not None:
                    _resize(self._descriptor, *self._size)
            elif isinstance(message.get("input"), str) and self._descriptor is not None:
                os.write(self._descriptor, message["input"].encode())


async def login(websocket: WebSocket, accounts: Accounts, name: str, method: str) -> None:
    """Run one sign-in in the browser and report how it ended."""
    if not same_origin(websocket):
        await websocket.close(_POLICY_VIOLATION)
        return
    await websocket.accept()
    window = _Window(websocket)
    closed = asyncio.create_task(window.follow())
    try:
        await websocket.send_json({"state": "preparing"})
        container, command = await accounts.login_command(name, method)
        await websocket.send_json({"state": "ready"})
        if not await _session(websocket, window, closed, container, command):
            return
        await websocket.send_json({"state": "checking"})
        connected = await accounts.finish_login(name)
        await websocket.send_json({"state": "connected" if connected else "failed"})
    except (AccountError, SandboxError) as exc:
        await websocket.send_json({"state": "failed", "message": str(exc)})
    except (WebSocketDisconnect, RuntimeError):
        return  # the window was closed
    finally:
        closed.cancel()
        await asyncio.gather(closed, return_exceptions=True)
    await websocket.close()


async def _session(
    websocket: WebSocket,
    window: _Window,
    closed: asyncio.Task[None],
    container: str,
    command: list[str],
) -> bool:
    """Run the program; whether it ended by itself rather than the window."""
    ours, theirs = pty.openpty()
    os.set_blocking(ours, False)
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True
        )
    except BaseException:
        os.close(ours)
        raise
    finally:
        os.close(theirs)
    shown = asyncio.create_task(_show(ours, websocket))
    window.attach(ours)
    try:
        await asyncio.wait({shown, closed}, timeout=_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
        return shown.done() and not closed.done()
    finally:
        window.attach(None)
        shown.cancel()
        await asyncio.gather(shown, return_exceptions=True)
        os.close(ours)
        await _stop(process, container)


async def _stop(process: asyncio.subprocess.Process, container: str) -> None:
    """End the container too: killing the client alone would leave it running."""
    removal = await asyncio.create_subprocess_exec(
        shutil.which("docker") or "docker", "rm", "--force", container,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )  # fmt: skip
    await removal.wait()
    await process.wait()
