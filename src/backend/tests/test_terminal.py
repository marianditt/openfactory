"""The sign-in terminal, driven over a real socket with a real program."""

import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect

from openfactory.accounts import AccountError

URL = "/api/accounts/claude-code/login?method=Subscription"
OWN = {"origin": "http://testserver"}
ASK = "code = input('Paste the code: '); print('got', code)"


class SignIn:
    """Accounts whose sign-in program is a small script."""

    def __init__(self, script: str, preparation: float = 0) -> None:
        self.script = script
        self.preparation = preparation
        self.finished: list[str] = []
        self.method = ""

    async def login_command(self, name: str, method: str):
        if name != "claude-code":
            raise AccountError("There is no such AI account.")
        self.method = method
        await asyncio.sleep(self.preparation)
        return "openfactory-login-test", [sys.executable, "-c", self.script]

    async def finish_login(self, name: str) -> bool:
        self.finished.append(name)
        return True


@pytest.fixture
def client(api_stack, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr("openfactory.terminal.shutil.which", lambda _name: "true")
    return TestClient(api_stack.app)


def drain(socket) -> tuple[bytes, list[dict]]:
    shown, states = b"", []
    while True:
        message = socket.receive()
        if message["type"] == "websocket.close":
            return shown, states
        if message.get("bytes") is not None:
            shown += message["bytes"]
        else:
            states.append(json.loads(message["text"]))


def test_the_user_talks_to_the_program_and_nothing_is_logged(
    client: TestClient, api_stack, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    api_stack.app.state.accounts = sign_in = SignIn(ASK)
    with client.websocket_connect(URL, headers=OWN) as socket:
        assert socket.receive_json() == {"state": "preparing"}
        assert socket.receive_json() == {"state": "ready"}
        socket.send_json({"columns": 100, "rows": 30})
        socket.send_json({"input": "s3cret-code\r"})
        shown, states = drain(socket)
    assert b"Paste the code:" in shown
    assert b"got s3cret-code" in shown
    assert states == [{"state": "checking"}, {"state": "connected"}]
    assert sign_in.finished == ["claude-code"]
    assert sign_in.method == "Subscription"
    assert "s3cret" not in caplog.text


@pytest.mark.parametrize("origin", ["https://evil.example", "null"])
def test_another_website_cannot_use_the_api(client: TestClient, origin: str) -> None:
    refused = client.post("/api/runs/run_1/cancel", headers={"origin": origin})
    assert refused.status_code == 403
    assert "access-control-allow-origin" not in refused.headers


@pytest.mark.parametrize("headers", [{}, OWN])
def test_the_cockpit_and_the_command_line_can_use_the_api(
    client: TestClient, headers: dict
) -> None:
    assert client.get("/api/health", headers=headers).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"origin": "https://evil.example"}, {"origin": "null"}])
def test_another_website_cannot_open_the_terminal(client, api_stack, headers: dict) -> None:
    api_stack.app.state.accounts = SignIn(ASK)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(URL, headers=headers):
        pass


@pytest.fixture
async def address(api_stack) -> AsyncIterator[str]:
    """The API behind the server it really runs on, which is quick to miss a browser."""
    config = uvicorn.Config(
        api_stack.app, port=0, log_config=None, ws_ping_interval=0.1, ws_ping_timeout=0.2
    )
    server = uvicorn.Server(config)
    serving = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110 - the server offers no event
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"127.0.0.1:{port}"
    server.should_exit = True
    await serving


async def test_the_window_can_be_used_while_the_sign_in_is_prepared(
    api_stack, address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("openfactory.terminal.shutil.which", lambda _name: "true")
    size = "import os; print('size', *os.get_terminal_size())"
    api_stack.app.state.accounts = SignIn(size, preparation=1)
    async with connect(f"ws://{address}{URL}", origin=f"http://{address}") as socket:
        await socket.send(json.dumps({"columns": 90, "rows": 20}))
        await socket.send(json.dumps({"input": "too early"}))
        messages = [message async for message in socket]
    assert json.loads(messages[-1]) == {"state": "connected"}
    shown = b"".join(message for message in messages if isinstance(message, bytes))
    assert shown == b"size 90 20\r\n"


async def test_closing_the_window_ends_the_program_and_its_container(
    api_stack, address: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    called = tmp_path / "called"
    docker = tmp_path / "docker"
    # Ends the program as removing its container does.
    docker.write_text(f'#!/bin/sh\necho "$@" > {called}\nkill $(cat {tmp_path}/pid)\n')
    docker.chmod(0o755)
    monkeypatch.setattr("openfactory.terminal.shutil.which", lambda _name: str(docker))
    script = f"import os; open('{tmp_path}/pid', 'w').write(str(os.getpid())); print('up'); input()"
    api_stack.app.state.accounts = sign_in = SignIn(script)
    async with connect(f"ws://{address}{URL}", origin=f"http://{address}") as socket:
        while not isinstance(await socket.recv(), bytes):
            pass
    async with asyncio.timeout(5):
        while not (called.exists() and called.read_text()):  # noqa: ASYNC110 - a file
            await asyncio.sleep(0.01)
    assert called.read_text() == "rm --force openfactory-login-test\n"
    assert sign_in.finished == []


def test_a_problem_is_shown_in_words(client: TestClient, api_stack) -> None:
    api_stack.app.state.accounts = SignIn(ASK)
    with client.websocket_connect("/api/accounts/other/login?method=x", headers=OWN) as socket:
        _, states = drain(socket)
    assert states[-1] == {"state": "failed", "message": "There is no such AI account."}
