"""The agents' only way out reaches the harnesses' hosts and nothing else."""

import asyncio

import pytest

from openfactory import egress


@pytest.fixture
async def proxy(monkeypatch: pytest.MonkeyPatch):
    async def echo(reader, writer) -> None:
        writer.write(b"echo:" + await reader.read(100))
        writer.close()

    upstream = await asyncio.start_server(echo, "127.0.0.1", 0)
    real = asyncio.open_connection

    async def connect(_host: str, _port: int):
        return await real(*upstream.sockets[0].getsockname())

    server = await egress.serve("127.0.0.1", 0)
    monkeypatch.setattr(egress.asyncio, "open_connection", connect)

    async def ask(request: bytes, body: bytes = b"") -> bytes:
        reader, writer = await real(*server.sockets[0].getsockname())
        writer.write(request)
        head = await reader.readuntil(b"\r\n\r\n")
        if body:
            writer.write(body)
            head += await reader.read()
        writer.close()
        return head

    yield ask
    server.close()
    upstream.close()


async def test_an_allowed_host_is_tunnelled(proxy) -> None:
    answer = await proxy(b"CONNECT api.anthropic.com:443 HTTP/1.1\r\n\r\n", b"hello")
    assert answer.startswith(b"HTTP/1.1 200")
    assert answer.endswith(b"echo:hello")


@pytest.mark.parametrize(
    "request_line",
    [
        "CONNECT example.com:443 HTTP/1.1",
        "CONNECT api.anthropic.com:80 HTTP/1.1",
        "CONNECT api.anthropic.com.example.com:443 HTTP/1.1",
        "CONNECT backend:8000 HTTP/1.1",
        "CONNECT 169.254.169.254:443 HTTP/1.1",
        "GET http://api.anthropic.com:443/ HTTP/1.1",
        "nonsense",
    ],
)
async def test_everything_else_is_refused(proxy, request_line: str) -> None:
    answer = await proxy(request_line.encode() + b"\r\n\r\n")
    assert answer.startswith(b"HTTP/1.1 403")
