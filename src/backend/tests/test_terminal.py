"""The sign-in terminal, driven over a real socket with a real program."""

import json
import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from openfactory import terminal
from openfactory.accounts import AccountError

URL = "/api/accounts/claude-code/login?method=Subscription"
OWN = {"origin": "http://testserver"}
ASK = "code = input('Paste the code: '); print('got', code)"


class SignIn:
    """Accounts whose sign-in program is a small script."""

    def __init__(self, script: str) -> None:
        self.script = script
        self.finished: list[str] = []
        self.method = ""

    async def login_command(self, name: str, method: str):
        if name != "claude-code":
            raise AccountError("There is no such AI account.")
        self.method = method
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
def test_the_cockpit_and_the_command_line_can_use_the_api(client: TestClient, headers: dict) -> None:
    assert client.get("/api/health", headers=headers).status_code == 200


@pytest.mark.parametrize("headers", [{}, {"origin": "https://evil.example"}, {"origin": "null"}])
def test_another_website_cannot_open_the_terminal(client, api_stack, headers: dict) -> None:
    api_stack.app.state.accounts = SignIn(ASK)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(URL, headers=headers):
        pass


async def test_closing_the_window_ends_the_program_and_its_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    docker = tmp_path / "docker"
    docker.write_text(f'#!/bin/sh\necho "$@" > {tmp_path}/called\n', encoding="utf-8")
    docker.chmod(0o755)
    monkeypatch.setattr("openfactory.terminal.shutil.which", lambda _name: str(docker))

    class Window:
        async def send_bytes(self, _data: bytes) -> None: ...

        async def receive_json(self) -> dict:
            raise WebSocketDisconnect(1001)

    command = [sys.executable, "-c", "input()"]
    assert not await terminal._session(Window(), "openfactory-login-test", command)
    called = (tmp_path / "called").read_text(encoding="utf-8")
    assert called == "rm --force openfactory-login-test\n"


def test_a_problem_is_shown_in_words(client: TestClient, api_stack) -> None:
    api_stack.app.state.accounts = SignIn(ASK)
    with client.websocket_connect("/api/accounts/other/login?method=x", headers=OWN) as socket:
        _, states = drain(socket)
    assert states[-1] == {"state": "failed", "message": "There is no such AI account."}
