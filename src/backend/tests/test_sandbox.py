"""The Docker sandbox: hardened command construction, streamed output, and
lifecycle guarantees (cancellation, a pruned image rebuild).

The docker binary and its subprocesses are faked throughout — these tests
prove how the sandbox *drives* Docker, never that Docker works.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from openfactory.config import Settings
from openfactory.sandbox.docker import DockerSandbox, _pump_stream


def sandbox_settings(tmp_path: Path, **overrides: object) -> Settings:
    """Sandbox settings for a fake docker, with per-test overrides."""
    return Settings(_env_file=None, host_workspaces_dir=tmp_path, **overrides)


class ChunkedStream:
    """A reader that hands out fixed-size chunks, the way a pipe does."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, n: int = -1) -> bytes:  # noqa: ARG002
        return self._chunks.pop(0) if self._chunks else b""


def test_the_agent_command_is_hardened_and_carries_no_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # given the hardened agent sandbox
    settings = sandbox_settings(tmp_path, sandbox_uid=1234, sandbox_gid=2345)
    monkeypatch.setattr(DockerSandbox, "_binary", lambda self: "/usr/bin/docker")  # noqa: ARG005
    sandbox = DockerSandbox(settings)

    # when the agent's command is assembled
    argv = sandbox.build_command(
        tmp_path, ["opencode", "run"], name="job"
    )

    # then the container is locked down
    assert "--read-only" in argv
    assert "--cap-drop" in argv and "ALL" in argv
    assert "no-new-privileges:true" in argv
    assert "--memory-swap" in argv
    assert "--ulimit" in argv
    assert argv.count("--volume") == 1
    assert f"{tmp_path}:/workspace" in argv
    assert "OPENFACTORY_GITHUB_TOKEN" not in argv
    assert "GITHUB_TOKEN" not in argv
    assert "1234:2345" in argv
    # The agent role: its own image and internal network, and the noexec
    # tmpfs flags.
    assert settings.agent_image in argv
    assert settings.agent_network in argv
    assert "/tmp:rw,noexec,nosuid,size=256m,mode=1777" in argv


def test_the_checks_role_gets_the_gate_profile(tmp_path: Path) -> None:
    """The checks role gets the gate image/network, roomier limits, and an
    exec-capable /tmp (go test links and runs its test binaries there)."""
    # given a sandbox for the checks role
    settings = sandbox_settings(tmp_path, sandbox_uid=1234, sandbox_gid=2345)
    sandbox = DockerSandbox(settings)

    # when the gate's command is assembled
    argv = sandbox.build_command(tmp_path, ["bash", "-lc", "make test"], name="gate", role="checks")

    # then it rides the gate's image and network with roomier limits
    assert settings.checks_image in argv
    assert settings.checks_network in argv
    assert "/tmp:rw,exec,nosuid,size=512m,mode=1777" in argv, "gate /tmp must allow exec"
    # The gate mounts the round's home; a tmpfs there would clash with it.
    assert not any(value.startswith("/home/agent:") for value in argv)
    index = argv.index("--memory")
    assert argv[index + 1] == "4g"


async def test_the_pump_splits_lines_of_any_length() -> None:
    """A single output line may exceed the StreamReader limit (64 KiB).

    The sandboxed agent emits NDJSON where one event can carry a whole file;
    the pump must keep streaming instead of raising like `readline` did.
    """
    # given one oversized line, a short one, and one without a newline
    long_line = b"x" * (64 * 1024 + 4096)
    payload = long_line + b"\n" + b"second\n" + b"no trailing newline"
    # The pump reads fixed-size chunks, so lines arrive torn apart.
    chunks = [payload[i : i + 1024] for i in range(0, len(payload), 1024)]
    forwarded: list[str] = []
    sink: list[str] = []

    async def forward(line: str) -> None:
        forwarded.append(line)

    # when the torn chunks stream through the pump
    await _pump_stream(ChunkedStream(chunks), sink, forward)

    # then every line arrived whole and the sink kept the raw output
    assert forwarded == [long_line.decode(), "second", "no trailing newline"]
    assert "".join(sink) == payload.decode() + "\n"


async def test_the_pump_sinks_without_forwarding() -> None:
    # given a stream with no consumer for parsed lines
    forwarded: list[str] = []
    sink: list[str] = []

    # when it is pumped into a sink only
    await _pump_stream(ChunkedStream([b"stderr noise\n", b"more\n"]), sink, None)

    # then nothing is forwarded and the sink saw every byte
    assert forwarded == []
    assert sink == ["stderr noise\n", "more\n"]


async def test_a_cancelled_wait_stops_its_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cancelled sandbox wait must not leave its container running."""
    # given a sandbox whose container never exits on its own
    settings = sandbox_settings(tmp_path, agent_timeout=60)
    monkeypatch.setattr(DockerSandbox, "_binary", lambda self: "/usr/bin/docker")  # noqa: ARG005
    launched: list[list[str]] = []
    removed: list[str] = []

    class _FakeStream:
        async def read(self, n: int = -1) -> bytes:  # noqa: ARG002
            return b""

    class _FakeProcess:
        def __init__(self, *, exits: bool = False) -> None:
            self.exits = exits
            self.returncode: int | None = 0 if exits else None
            self.stdout = _FakeStream()
            self.stderr = _FakeStream()

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            if self.returncode is None:
                await asyncio.sleep(3600)
            return self.returncode or 0

    async def fake_exec(*argv: str, **_kwargs: object) -> _FakeProcess:
        launched.append(list(argv))
        if len(argv) > 2 and argv[1] == "rm":
            removed.append(argv[-1])
            return _FakeProcess(exits=True)
        return _FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    sandbox = DockerSandbox(settings)

    # when the run is cancelled while it waits
    task = asyncio.create_task(
        sandbox.run(tmp_path, ["opencode", "run"], run_id="run_stuck")
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # then the container was attributable to its run, and the cancelled wait
    # force-removed the one it started.
    assert any("openfactory.run=run_stuck" in argv for argv in launched)
    assert len(removed) == 1


async def test_a_pruned_image_is_rebuilt_and_the_run_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reset that prunes the local image must not fail the next run."""
    # given the factory layout of a running stack: the checkout one level
    # below the mounted factory directory, and a first `docker run` that
    # fails because its image was pruned
    checkout = tmp_path / "openfactory" / "docker" / "agent"
    checkout.mkdir(parents=True)
    (checkout / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    settings = sandbox_settings(tmp_path, project_dir=tmp_path)
    monkeypatch.setattr(DockerSandbox, "_binary", lambda self: "/usr/bin/docker")  # noqa: ARG005
    calls: list[list[str]] = []

    class _Stream:
        def __init__(self, data: bytes = b"") -> None:
            self.data = data
            self.sent = False

        async def read(self, n: int = -1) -> bytes:  # noqa: ARG002
            if self.sent:
                return b""
            self.sent = True
            return self.data

    class _Process:
        def __init__(self, code: int, stderr: bytes = b"") -> None:
            self.returncode: int | None = code
            self.stdout = _Stream()
            self.stderr = _Stream(stderr)
            self._stderr = stderr

        def kill(self) -> None:
            self.returncode = -9

        async def wait(self) -> int:
            return self.returncode or 0

        async def communicate(self, _input: bytes | None = None) -> tuple[bytes, bytes]:
            return b"", self._stderr

    async def fake_exec(*argv: str, **_kwargs: object) -> _Process:
        calls.append(list(argv))
        if argv[1] == "run":
            if sum(call[1] == "run" for call in calls) == 1:
                return _Process(
                    125,
                    b"Unable to find image 'openfactory-sandbox:dev' locally\n"
                    b"pull access denied for openfactory-sandbox\n",
                )
            return _Process(0)
        if argv[1] == "build":
            return _Process(0)
        raise AssertionError(f"unexpected docker call: {argv}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    # when the run is dispatched against the pruned image
    result = await DockerSandbox(settings).run(
        tmp_path, ["opencode", "run"], run_id="run_pruned"
    )

    # then the image was rebuilt from the checkout and the run succeeded
    assert result.returncode == 0
    builds = [call for call in calls if call[1] == "build"]
    assert len(builds) == 1
    assert "-t" in builds[0] and "openfactory-agent:dev" in builds[0]
    assert builds[0][-1] == str(checkout)
    assert sum(call[1] == "run" for call in calls) == 2
