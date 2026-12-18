from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.github import PullRequest
from openfactory.connectors.models import get_model_connector
from openfactory.connectors.plugins import load_plugins
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.manifest import AgentConfig, Manifest, load_manifest, save_manifest
from openfactory.models import InterruptStatus, RunCreate, RunStatus
from openfactory.sandbox.docker import DockerSandbox, _pump_stream
from openfactory.store import Store
from openfactory.testing import FakeAgent, FixtureRepoProvider
from openfactory.tokens import TokenBroker, token_hash

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_sandbox_command_hardening_and_secret_handling(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings = Settings(
        _env_file=None,
        host_workspaces_dir=tmp_path,
        sandbox_uid=1234,
        sandbox_gid=2345,
    )
    monkeypatch.setattr(DockerSandbox, "_binary", lambda self: "/usr/bin/docker")
    sandbox = DockerSandbox(settings)
    argv = sandbox.build_command(
        tmp_path, ["opencode", "run"], name="job", llm_key="sk-super-secret"
    )

    assert "sk-super-secret" not in argv
    assert "--read-only" in argv
    assert "--cap-drop" in argv and "ALL" in argv
    assert "no-new-privileges:true" in argv
    assert "--memory-swap" in argv
    assert "--ulimit" in argv
    assert argv.count("--volume") == 1
    assert f"{tmp_path}:/workspace" in argv
    assert "OPENFACTORY_LLM_KEY" in argv
    assert "OPENFACTORY_GITHUB_TOKEN" not in argv
    assert "GITHUB_TOKEN" not in argv
    assert "1234:2345" in argv
    # The agent role: its own image and internal network, and the noexec
    # tmpfs flags.
    assert settings.agent_image in argv
    assert settings.agent_network in argv
    assert "/tmp:rw,noexec,nosuid,size=256m,mode=1777" in argv


def test_sandbox_role_profiles(tmp_path: Path) -> None:
    """The checks role gets the gate image/network, roomier limits, and an
    exec-capable /tmp (go test links and runs its test binaries there)."""
    settings = Settings(
        _env_file=None, host_workspaces_dir=tmp_path, sandbox_uid=1234, sandbox_gid=2345
    )
    sandbox = DockerSandbox(settings)
    argv = sandbox.build_command(tmp_path, ["bash", "-lc", "make test"], name="gate", role="checks")

    assert settings.checks_image in argv
    assert settings.checks_network in argv
    assert "/tmp:rw,exec,nosuid,size=512m,mode=1777" in argv, "gate /tmp must allow exec"
    # Memory follows the roomier gate profile.
    index = argv.index("--memory")
    assert argv[index + 1] == "4g"


async def test_pump_stream_splits_lines_without_a_length_limit() -> None:
    """A single output line may exceed the StreamReader limit (64 KiB).

    The sandboxed agent emits NDJSON where one event can carry a whole file;
    the pump must keep streaming instead of raising like `readline` did.
    """

    class _Chunked:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)

        async def read(self, n: int = -1) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

    long_line = b"x" * (64 * 1024 + 4096)
    payload = long_line + b"\n" + b"second\n" + b"no trailing newline"
    # The pump reads fixed-size chunks, so lines arrive torn apart.
    chunks = [payload[i : i + 1024] for i in range(0, len(payload), 1024)]
    forwarded: list[str] = []
    sink: list[str] = []

    async def forward(line: str) -> None:
        forwarded.append(line)

    await _pump_stream(_Chunked(chunks), sink, forward)

    assert forwarded == [long_line.decode(), "second", "no trailing newline"]
    assert "".join(sink) == payload.decode() + "\n"


async def test_pump_stream_sinks_without_forwarding() -> None:
    class _Chunked:
        def __init__(self, chunks: list[bytes]) -> None:
            self._chunks = list(chunks)

        async def read(self, n: int = -1) -> bytes:
            return self._chunks.pop(0) if self._chunks else b""

    forwarded: list[str] = []
    sink: list[str] = []

    await _pump_stream(_Chunked([b"stderr noise\n", b"more\n"]), sink, None)

    assert forwarded == []
    assert sink == ["stderr noise\n", "more\n"]


async def test_sandbox_cancellation_stops_the_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A cancelled sandbox wait must not leave its container running."""
    settings = Settings(_env_file=None, host_workspaces_dir=tmp_path, agent_timeout=60)
    monkeypatch.setattr(DockerSandbox, "_binary", lambda self: "/usr/bin/docker")
    launched: list[list[str]] = []
    removed: list[str] = []

    class _FakeStream:
        async def read(self, n: int = -1) -> bytes:
            return b""

    class _FakeProcess:
        def __init__(self, *, exits: bool = False) -> None:
            # A container that never exits on its own; the `rm -f` helper does.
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

    task = asyncio.create_task(
        sandbox.run(tmp_path, ["opencode", "run"], run_id="run_stuck")
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Every container is attributable to its run, and the cancelled wait
    # force-removed the one it started.
    assert any("openfactory.run=run_stuck" in argv for argv in launched)
    assert len(removed) == 1


async def test_sandbox_rebuilds_a_pruned_image_and_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A reset that prunes the local image must not fail the next run."""
    # The backend sees the factory directory mounted read-only, with the
    # checkout one level below it — the layout used by the running stack.
    checkout = tmp_path / "openfactory" / "docker" / "agent"
    checkout.mkdir(parents=True)
    (checkout / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    settings = Settings(
        _env_file=None,
        host_workspaces_dir=tmp_path,
        project_dir=tmp_path,
    )
    monkeypatch.setattr(DockerSandbox, "_binary", lambda self: "/usr/bin/docker")
    calls: list[list[str]] = []

    class _Stream:
        def __init__(self, data: bytes = b"") -> None:
            self.data = data
            self.sent = False

        async def read(self, n: int = -1) -> bytes:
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

        async def communicate(self) -> tuple[bytes, bytes]:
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
    result = await DockerSandbox(settings).run(
        tmp_path, ["opencode", "run"], run_id="run_pruned"
    )

    assert result.returncode == 0
    builds = [call for call in calls if call[1] == "build"]
    assert len(builds) == 1
    assert "-t" in builds[0] and "openfactory-agent:dev" in builds[0]
    assert builds[0][-1] == str(checkout)
    assert sum(call[1] == "run" for call in calls) == 2


async def test_gateway_issues_and_revokes_virtual_key(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        sandbox_virtual_keys=True,
        db_path=tmp_path / "openfactory.db",
    )
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    broker = TokenBroker(settings, store)

    key = await broker.issue("run_1", "factory-implementer", models=["coder"])
    assert key.key.startswith("ofk_")
    assert key.virtual is True
    # The store keeps only the hash; the token itself never lands in the DB.
    row = await store.get_gateway_token(token_hash(key.key))
    assert row is not None
    assert row["run_id"] == "run_1"
    assert row["models"] == ["coder"]
    assert await store.get_gateway_token(token_hash("ofk_not-a-real-token")) is None

    await broker.revoke(key)
    assert await store.get_gateway_token(token_hash(key.key)) is None


def test_container_path_env_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFACTORY_DB", "/data/openfactory.db")
    monkeypatch.setenv("OPENFACTORY_WORKSPACES", "/data/workspaces")
    monkeypatch.setenv("OPENFACTORY_MIRRORS", "/data/mirrors")
    monkeypatch.setenv("OPENFACTORY_HOST_WORKSPACES", "/host/workspaces")
    settings = Settings(_env_file=None)
    assert str(settings.db_path) == "/data/openfactory.db"
    assert str(settings.workspaces_dir) == "/data/workspaces"
    assert str(settings.mirrors_dir) == "/data/mirrors"
    assert str(settings.host_workspaces_dir) == "/host/workspaces"

    monkeypatch.delenv("OPENFACTORY_DB")
    monkeypatch.setenv("OPENFACTORY_DB_PATH", "/data/canonical.db")
    assert str(Settings(_env_file=None).db_path) == "/data/canonical.db"


def test_defaults_live_under_state_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "OPENFACTORY_DB_PATH",
        "OPENFACTORY_DB",
        "OPENFACTORY_WORKSPACES_DIR",
        "OPENFACTORY_WORKSPACES",
        "OPENFACTORY_MIRRORS_DIR",
        "OPENFACTORY_MIRRORS",
        "OPENFACTORY_PLUGIN_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)
    assert str(settings.db_path) == ".openfactory/data/openfactory.db"
    assert str(settings.workspaces_dir) == ".openfactory/data/workspaces"
    assert str(settings.mirrors_dir) == ".openfactory/data/mirrors"
    assert str(settings.plugin_path) == ".openfactory/openfactory_plugins"
    assert Manifest().plugins.path == ".openfactory/openfactory_plugins"


def test_generated_env_beats_legacy_root_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("OPENFACTORY_DB_PATH", "OPENFACTORY_DB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text(
        "OPENFACTORY_DB_PATH=legacy.db\n", encoding="utf-8"
    )
    (tmp_path / ".openfactory").mkdir()
    (tmp_path / ".openfactory" / ".env").write_text(
        "OPENFACTORY_DB_PATH=generated.db\n", encoding="utf-8"
    )

    assert Settings().db_path == Path("generated.db")


def test_manifest_roundtrip(tmp_path: Path) -> None:
    manifest = Manifest()
    file = save_manifest(manifest, tmp_path / "openfactory.yaml")
    loaded = load_manifest(file)
    assert loaded.project.name == "openfactory"
    assert loaded.apiVersion == "openfactory/v1"
    # The generated .env is owned by the CLI; the manifest records only the
    # non-secret choices and never carries credentials.
    raw = file.read_text(encoding="utf-8")
    assert "LITELLM_MASTER_KEY" not in raw
    assert "OPENCODE_API_KEY" not in raw


def test_manifest_upgrades_a_flat_sandbox_section(tmp_path: Path) -> None:
    """A pre-split manifest's single image/network/timeout becomes the agent
    profile's; the checks profile gets its defaults."""
    legacy = tmp_path / "openfactory.yaml"
    legacy.write_text(
        "\n".join(
            [
                "apiVersion: openfactory/v1",
                "project:",
                "  name: openfactory",
                "sandbox:",
                "  image: openfactory-sandbox:dev",
                "  network: openfactory-sandbox",
                "  timeout: 1800",
                "  uid: 1000",
                "  gid: 1000",
                "  virtual_keys: true",
                "checks:",
                "  auto: false",
            ]
        ),
        encoding="utf-8",
    )

    manifest = load_manifest(legacy)
    assert manifest.sandbox.agent.image == "openfactory-sandbox:dev"
    assert manifest.sandbox.agent.network == "openfactory-sandbox"
    assert manifest.sandbox.agent.timeout == 1800
    assert manifest.sandbox.checks.image == "openfactory-gate:dev"
    assert manifest.sandbox.checks.network == "openfactory-gate"
    assert manifest.sandbox.checks.timeout == 3600
    assert manifest.sandbox.uid == 1000
    # A second save/load keeps the upgraded shape (idempotent migration).
    reloaded = load_manifest(save_manifest(manifest, tmp_path / "again.yaml"))
    assert reloaded.sandbox.agent.image == "openfactory-sandbox:dev"
    assert reloaded.sandbox.checks.network == "openfactory-gate"


def test_manifest_agents_roundtrip(tmp_path: Path) -> None:
    # Defaults: the implementer and the planner, one entry each. Skills are
    # files under the state dir now; the manifest carries no skill bodies.
    manifest = Manifest()
    assert set(manifest.agents) == {"implementer", "planner"}
    file = save_manifest(manifest, tmp_path / "openfactory.yaml")
    raw = file.read_text(encoding="utf-8")
    assert "agents:" in raw
    assert "skill:" not in raw
    assert set(load_manifest(file).agents) == {"implementer", "planner"}

    # A manifest written before the plan workflow loads with the planner's
    # entry added; manifests written with per-agent skills ignore them.
    legacy = save_manifest(
        Manifest(agents={"implementer": AgentConfig()}), tmp_path / "legacy.yaml"
    )
    assert set(load_manifest(legacy).agents) == {"implementer", "planner"}

    with_skill = tmp_path / "with-skill.yaml"
    with_skill.write_text(
        "apiVersion: openfactory/v1\n"
        "agents:\n"
        "  implementer:\n"
        "    skill: |\n"
        "      Old inline skill bodies are ignored.\n",
        encoding="utf-8",
    )
    loaded = load_manifest(with_skill)
    assert set(loaded.agents) == {"implementer", "planner"}


def test_compose_serves_the_gateway_from_the_backend() -> None:
    import yaml

    stack = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    services = stack["services"]
    # The LiteLLM sidecar and its key database are gone: the backend's own
    # proxy is the model gateway.
    assert "litellm" not in services
    assert "litellm-db" not in services
    backend = services["backend"]
    # Agent sandboxes reach the proxy over the internal agent network only.
    assert "agent" in backend["networks"]
    assert (
        backend["environment"]["OPENFACTORY_AGENT_GATEWAY_BASE_URL"]
        == "http://backend:8000/gateway/v1"
    )
    assert "depends_on" not in backend
    networks = stack["networks"]
    # The split: the agent network is internal (no egress — the gateway
    # proxy is its only other member); the checks network has egress for
    # dependency pulls and docker-in-docker, and no OpenFactory service
    # joins it.
    assert networks["agent"]["internal"] is True
    assert "internal" not in networks["checks"]
    assert set(services) == {"backend", "cockpit"}
    assert "agent" not in services["cockpit"].get("networks", [])


def test_compose_never_clobbers_env_file_secrets() -> None:
    import yaml

    stack = yaml.safe_load((REPO_ROOT / "compose.yaml").read_text(encoding="utf-8"))
    for service in ("backend", "cockpit"):
        env = stack["services"][service].get("environment", {})
        # `environment:` overrides env_file; re-declaring a secret here would
        # resolve ${VAR:-} from the compose process and replace the real key
        # with an empty string when the shell does not export it.
        assert "OPENCODE_API_KEY" not in env, service
        assert "OPENFACTORY_OPENAI_API_KEY" not in env, service
    # The backend loads its secrets from the generated env file.
    assert "env_file" in stack["services"]["backend"]


def test_plugin_registry_loads_model_connector(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "demo.py").write_text(
        """
from dataclasses import dataclass
from openfactory.connectors.models import register_model_connector

@dataclass
class DemoConnector:
    name: str = "demo-plugin"
    description: str = "demo"

register_model_connector(DemoConnector())
""",
        encoding="utf-8",
    )
    settings = Settings(_env_file=None, plugin_path=plugins)
    load_plugins(settings)
    assert get_model_connector("demo-plugin").description == "demo"


class FakePRProvider(FixtureRepoProvider):
    name = "fakepr"
    supports_pull_requests = True

    async def issue_context(self, repo_ref: str | None, issue: str | None) -> str:
        return "Issue: Add a report"

    async def publish(
        self, workspace: Path, *, repo_ref: str | None, title: str, body: str
    ) -> PullRequest | None:
        return PullRequest(number=9, url="https://example.test/pull/9", state="open")

    async def merge_pull_request(
        self, repo_ref: str | None, number: int, *, title: str
    ) -> str:
        assert number == 9
        return "merged-sha"

    async def close_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        assert number == 9
        return PullRequest(number=number, url="https://example.test/pull/9", state="closed")

    async def sync_pull_request(self, repo_ref: str | None, number: int) -> PullRequest:
        return PullRequest(number=number, url="https://example.test/pull/9", state="merged")


async def test_graph_pr_review_and_merge(tmp_path: Path) -> None:
    register_repo_provider("fakepr", FakePRProvider)
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        mirrors_dir=tmp_path / "mirrors",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        testing=True,
        repo_connector="fakepr",
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, FakeAgent(settings), checkpointer)
        run = await store.create_run(
            RunCreate(task="Add pagination", repo="owner/name", issue="3")
        )

        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["agent_question"]
        await store.answer_interrupt(run.id, pending[0].id, "Yes, add tests")

        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        reviewed = await store.get_run(run.id)
        assert reviewed is not None
        assert reviewed.status is RunStatus.NEEDS_INPUT
        assert reviewed.pr_number == 9
        assert reviewed.pr_url == "https://example.test/pull/9"
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert pending[0].kind.value == "pr_review"

        await store.answer_interrupt(run.id, pending[0].id, "Approve and merge")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert finished.pr_state == "merged"
        assert finished.merged_sha == "merged-sha"
        assert "Merged PR #9" in (finished.summary or "")


async def test_graph_pr_review_reject_closes_pr(tmp_path: Path) -> None:
    register_repo_provider("fakepr", FakePRProvider)
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        mirrors_dir=tmp_path / "mirrors",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        testing=True,
        repo_connector="fakepr",
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, FakeAgent(settings), checkpointer)
        run = await store.create_run(RunCreate(task="Add pagination", repo="owner/name"))

        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        await store.answer_interrupt(run.id, pending[0].id, "Yes, add tests")

        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert pending[0].kind.value == "pr_review"
        assert "Reject and close" in pending[0].payload["choices"]

        await store.answer_interrupt(run.id, pending[0].id, "Reject and close")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert finished.pr_state == "closed"
        assert finished.merged_sha is None
        assert "rejected" in (finished.summary or "")

        merge_events = [
            event
            for event in await store.list_events(run.id)
            if event.type == "phase.finished" and event.data.get("phase") == "merge"
        ]
        assert merge_events
        assert merge_events[-1].data.get("closed") is True
        assert merge_events[-1].data.get("merged") is False


async def test_graph_pr_review_free_text_is_not_an_action(tmp_path: Path) -> None:
    """Only the defined choices decide a review — never free text.

    The old behavior matched answer prefixes ("lgtm", "reject", …) to merge or
    close the PR; free text is now reserved for agents, so prose falls through
    to the non-destructive branch and the PR is left open.
    """
    register_repo_provider("fakepr", FakePRProvider)
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        mirrors_dir=tmp_path / "mirrors",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        testing=True,
        repo_connector="fakepr",
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, FakeAgent(settings), checkpointer)
        run = await store.create_run(RunCreate(task="Add pagination", repo="owner/name"))

        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        await store.answer_interrupt(run.id, pending[0].id, "Yes, add tests")

        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert pending[0].kind.value == "pr_review"
        # The destructive choice is marked in the payload; the cockpit styles
        # exactly these as danger buttons instead of guessing from the label.
        assert pending[0].payload["destructive"] == ["Reject and close"]

        # Prose that used to read as "approve" via prefix matching.
        await store.answer_interrupt(run.id, pending[0].id, "lgtm, ship it please")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        # The unrecognized answer took the non-destructive branch: no merge,
        # no close — the PR is simply left open.
        assert finished.pr_state == "open"
        assert finished.merged_sha is None
        assert "left open" in (finished.summary or "")


async def test_respond_refuses_free_text_for_decision_interrupts(
    tmp_path: Path,
) -> None:
    """The respond API is the boundary: decisions take exact choices only.

    Prose that used to be prefix-matched into a merge/close/fail is refused
    with 409 and leaves the interrupt pending. Agent questions keep free
    text, because the answer is consumed by the agent, never matched into an
    action.
    """
    from fastapi import FastAPI

    from openfactory.api.routes import router
    from openfactory.automation.graph import PR_REVIEW_CHOICES
    from openfactory.models import InterruptKind

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    class _IdleWorker:
        def wake(self) -> None:
            pass

    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.worker = _IdleWorker()

    run = await store.create_run(RunCreate(task="Add pagination"))
    review = await store.create_interrupt(
        run.id,
        InterruptKind.PR_REVIEW,
        "Review pull request #9",
        body="Approve, reject, or leave open.",
        payload={
            "choices": list(PR_REVIEW_CHOICES),
            "destructive": ["Reject and close"],
        },
    )
    question = await store.create_interrupt(
        run.id,
        InterruptKind.AGENT_QUESTION,
        "The agent needs a clarification",
        body="Should the report write to stdout?",
        payload={},
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Prose that used to read as "approve" is refused, and the pending
        # interrupt is left untouched for a real choice.
        refused = await client.post(
            f"/api/runs/{run.id}/interrupts/{review.id}/respond",
            json={"response": "lgtm, please merge it"},
        )
        assert refused.status_code == 409
        assert "defined choices" in refused.json()["detail"]

        untouched = await store.get_interrupt(review.id)
        assert untouched is not None
        assert untouched.status is InterruptStatus.PENDING
        assert untouched.response is None

        # The exact choice is accepted.
        accepted = await client.post(
            f"/api/runs/{run.id}/interrupts/{review.id}/respond",
            json={"response": "Leave open"},
        )
        assert accepted.status_code == 200
        answered = await store.get_interrupt(review.id)
        assert answered is not None
        assert answered.response == "Leave open"

        # Agent questions keep free text.
        free = await client.post(
            f"/api/runs/{run.id}/interrupts/{question.id}/respond",
            json={"response": "Yes — write it to stdout."},
        )
        assert free.status_code == 200


async def test_agent_model_settings_roundtrip(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    assert await store.get_agent_model("implementer") is None
    await store.set_agent_model("implementer", "kimi-k3")
    assert await store.get_agent_model("implementer") == "kimi-k3"
    # Upsert, not duplicate.
    await store.set_agent_model("implementer", "glm-5.3")
    assert await store.get_agent_model("implementer") == "glm-5.3"
    assert await store.get_agent_model("reviewer") is None


async def test_agent_model_settings_survive_reopen(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    await store.set_agent_model("implementer", "kimi-k3")

    # A "backend restart" reconnects to the same database file.
    reopened = Store(settings.db_path)
    await reopened.init()
    assert await reopened.get_agent_model("implementer") == "kimi-k3"


def test_the_proxy_resolves_aliases_per_connector_defaults() -> None:
    """The coder alias maps to the preset default; switching rides switch/*."""
    settings = Settings(_env_file=None, zen_coder_model="glm-5.3")
    connector = get_model_connector("opencode-go")

    # Selecting the Go preset applies its endpoint and default models.
    assert connector.default_base_url == "https://opencode.ai/inference/go/openai/v1"
    assert connector.default_coder_model == "glm-5.3"

    from openfactory.proxy import resolve_model

    settings.zen_coder_model = connector.default_coder_model
    assert resolve_model(settings, "coder") == "glm-5.3"
    assert resolve_model(settings, "switch/kimi-k3") == "kimi-k3"


async def test_connector_models_fetches_the_catalog() -> None:
    from openfactory.connectors.models import connector_models

    seen_headers: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.update(request.headers)
        return httpx.Response(
            200,
            json={"data": [{"id": "kimi-k3"}, {"id": "glm-5.3"}, {"id": "kimi-k3"}]},
        )

    settings = Settings(
        _env_file=None,
        model_connector="opencode-go",
        zen_base_url="https://opencode.test/inference/go/openai/v1",
        opencode_api_key="sk-test",
    )
    models = await connector_models(settings, transport=httpx.MockTransport(handler))

    assert models == ["glm-5.3", "kimi-k3"]  # unique and sorted
    assert seen_headers.get("authorization") == "Bearer sk-test"
    assert seen_headers.get("x-opencode-session") == "ses_openfactory"


async def test_connector_models_fails_soft() -> None:
    from openfactory.connectors.models import connector_models

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    settings = Settings(
        _env_file=None,
        model_connector="opencode-zen",
        zen_base_url="https://opencode.test/inference/openai/v1",
    )
    assert await connector_models(settings, transport=httpx.MockTransport(handler)) == []


async def test_preflight_model_sends_one_tiny_completion() -> None:
    from openfactory.connectors.models import preflight_model

    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

    settings = Settings(
        _env_file=None,
        model_connector="opencode-go",
        zen_base_url="https://opencode.test/inference/go/openai/v1",
        opencode_api_key="sk-test",
    )
    result = await preflight_model(
        settings, "kimi-k3", transport=httpx.MockTransport(handler)
    )

    assert result.ok is True
    assert result.reason == "ok"
    assert seen["url"] == "https://opencode.test/inference/go/openai/v1/chat/completions"
    headers = seen["headers"]
    assert headers["authorization"] == "Bearer sk-test"
    assert headers["x-opencode-session"] == "ses_openfactory"
    payload = seen["payload"]
    assert payload["model"] == "kimi-k3"
    assert payload["max_tokens"] == 8


@pytest.mark.parametrize(
    ("status_code", "payload", "reason", "fragment"),
    [
        (
            400,
            {"error": {"message": "Model big-pickle isn't included in OpenCode Go."}},
            "not_included",
            "isn't included",
        ),
        (
            429,
            {
                "error": {
                    "type": "FreeUsageLimitError",
                    "message": "Free usage limit reached.",
                }
            },
            "rate_limited",
            "Free usage limit",
        ),
        (401, {"error": {"message": "bad key"}}, "unauthorized", "bad key"),
        (404, {"error": {"message": "no such model"}}, "not_found", "no such model"),
        (500, {"error": {"message": "boom"}}, "error", "500: boom"),
    ],
)
async def test_preflight_model_classifies_provider_failures(
    status_code: int, payload: dict, reason: str, fragment: str
) -> None:
    from openfactory.connectors.models import preflight_model

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=payload)

    settings = Settings(
        _env_file=None,
        model_connector="opencode-go",
        zen_base_url="https://opencode.test/inference/go/openai/v1",
        opencode_api_key="sk-test",
    )
    result = await preflight_model(
        settings, "big-pickle", transport=httpx.MockTransport(handler)
    )

    assert result.ok is False
    assert result.reason == reason
    assert fragment in result.message


async def test_preflight_model_reports_unreachable_endpoint() -> None:
    from openfactory.connectors.models import preflight_model

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    settings = Settings(
        _env_file=None,
        model_connector="opencode-zen",
        zen_base_url="https://opencode.test/inference/openai/v1",
        opencode_api_key="sk-test",
    )
    result = await preflight_model(
        settings, "big-pickle", transport=httpx.MockTransport(handler)
    )

    assert result.ok is False
    assert result.reason == "unreachable"
    assert "could not reach" in result.message


async def test_preflight_model_omits_auth_for_keyless_endpoints() -> None:
    from openfactory.connectors.models import preflight_model

    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={"choices": []})

    settings = Settings(
        _env_file=None,
        model_connector="openai-compatible",
        openai_base_url="http://localhost:11434/v1",
        openai_api_key=None,
    )
    result = await preflight_model(
        settings, "qwen2.5-coder:7b", transport=httpx.MockTransport(handler)
    )

    assert result.ok is True
    assert "authorization" not in seen
    assert "x-opencode-session" not in seen


async def test_set_agent_model_preflights_before_saving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import FastAPI

    from openfactory.api.routes import router
    from openfactory.models import ModelPreflight

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store

    async def catalog(*args: object, **kwargs: object) -> list[str]:
        return ["glm-5.3", "kimi-k3"]

    monkeypatch.setattr("openfactory.api.routes.connector_models", catalog)

    checked: list[str] = []

    async def reject(settings_: Settings, model: str, **kwargs: object) -> ModelPreflight:
        checked.append(model)
        return ModelPreflight(
            model=model,
            ok=False,
            reason="not_included",
            message="Model big-pickle isn't included in OpenCode Go.",
        )

    monkeypatch.setattr("openfactory.api.routes.preflight_model", reject)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        rejected = await client.put(
            "/api/agents/implementer/model", json={"model": "big-pickle"}
        )

    assert rejected.status_code == 409
    assert rejected.json()["detail"] == "Model big-pickle isn't included in OpenCode Go."
    assert checked == ["big-pickle"]
    assert await store.get_agent_model("implementer") is None

    async def accept(settings_: Settings, model: str, **kwargs: object) -> ModelPreflight:
        checked.append(model)
        return ModelPreflight(model=model, ok=True, reason="ok", message="ok")

    monkeypatch.setattr("openfactory.api.routes.preflight_model", accept)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        accepted = await client.put(
            "/api/agents/implementer/model", json={"model": "glm-5.3"}
        )

    assert accepted.status_code == 200
    assert checked == ["big-pickle", "glm-5.3"]
    assert await store.get_agent_model("implementer") == "glm-5.3"


def test_gateway_issues_switch_scoped_keys() -> None:
    from openfactory.connectors.models import KEY_MODELS, switch_model_id

    assert switch_model_id("kimi-k3") == "switch/kimi-k3"
    # Session keys cover both agents' aliases plus the switch namespace.
    assert KEY_MODELS == ["coder", "planner", "switch/*"]


def test_test_factory_requires_explicit_testing() -> None:
    from openfactory.testing import FakeAgent, FakeGate, FixtureRepoProvider

    production = Settings(_env_file=None)
    with pytest.raises(RuntimeError):
        FakeAgent(production)
    with pytest.raises(RuntimeError):
        FakeGate(production)
    with pytest.raises(RuntimeError):
        FixtureRepoProvider(production)


def test_production_agent_is_opencode() -> None:
    from openfactory.agents import OpenCodeAgent, get_agent_runner

    runner = get_agent_runner(Settings(_env_file=None))
    assert isinstance(runner, OpenCodeAgent)


def test_opencode_free_connector_is_removed() -> None:
    from openfactory.connectors.models import available_model_connectors
    from openfactory.manifest import ModelsConfig

    # The free tier is served to the OpenCode app only, so the connector cannot
    # work through the gateway and is gone. Legacy values upgrade to Console.
    assert "opencode-free" not in available_model_connectors()
    settings = Settings(_env_file=None, model_connector="opencode-free")
    assert settings.model_connector == "opencode-zen"
    manifest = Manifest(models=ModelsConfig(connector="opencode-free"))
    assert manifest.models.connector == "opencode-zen"


def test_opencode_go_connector_sends_session_header() -> None:
    from openfactory.connectors.models import connector_requires_key, upstream

    settings = Settings(
        _env_file=None,
        model_connector="opencode-go",
        zen_base_url="https://opencode.ai/inference/go/openai/v1",
        zen_coder_model="kimi-k3",
    )
    base, key, session_header = upstream(settings)
    assert base == "https://opencode.ai/inference/go/openai/v1"
    assert key == settings.opencode_api_key
    # Go rejects chat requests without the stable session header; the proxy
    # attaches it server-side on every forwarded request.
    assert session_header is True
    assert connector_requires_key("opencode-go") is True


def test_opencode_zen_connector_targets_console_inference() -> None:
    from openfactory.connectors.models import upstream

    settings = Settings(
        _env_file=None,
        model_connector="opencode-zen",
        zen_base_url="https://opencode.ai/inference/openai/v1",
        zen_coder_model="claude-opus-5",
    )
    base, _, session_header = upstream(settings)
    assert base == "https://opencode.ai/inference/openai/v1"
    assert session_header is True  # Console routes per conversation too


async def test_retry_run_creates_a_fresh_run_from_a_failed_one(tmp_path: Path) -> None:
    from fastapi import FastAPI

    from openfactory.api.routes import router
    from openfactory.models import RunWorkflow

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class _IdleWorker:
        def __init__(self) -> None:
            self.woke = False

        def wake(self) -> None:
            self.woke = True

    worker = _IdleWorker()
    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = recorder
    app.state.worker = worker

    source = await store.create_run(
        RunCreate(
            task="Fix the name input",
            repo="owner/repo",
            issue="42",
            workflow=RunWorkflow.PLAN,
        )
    )
    await store.finish_run(source.id, RunStatus.FAILED, error="boom")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(f"/api/runs/{source.id}/retry")
        assert response.status_code == 201
        retry = response.json()
        assert retry["id"] != source.id
        assert retry["status"] == RunStatus.QUEUED.value
        assert retry["task"] == source.task
        assert retry["repo"] == source.repo
        assert retry["issue"] == source.issue
        assert retry["workflow"] == RunWorkflow.PLAN.value

        refused = await client.post(f"/api/runs/{retry['id']}/retry")
        # The retried run is still active, so it cannot be retried again.
        assert refused.status_code == 409
        missing = await client.post("/api/runs/run_unknown/retry")
        assert missing.status_code == 404

    assert worker.woke is True
    original = await store.get_run(source.id)
    assert original is not None
    assert original.status is RunStatus.FAILED
    events = await store.list_events(retry["id"])
    assert events[0].type == "run.created"
    assert events[0].data["retried_from"] == source.id
    diagnostics = await store.list_system_events(kind="run.retried")
    assert diagnostics[0].data == {
        "source_run_id": source.id,
        "source_status": RunStatus.FAILED.value,
    }


async def test_resume_verification_endpoints(tmp_path: Path) -> None:
    """Resume-verification is offered exactly for escalation-cancelled runs.

    The GET reports eligibility; the POST requeues a cancelled run for a
    gates-only resume. Anything else — an active run, a cancelled run the
    user stopped some other way, an unknown id — is refused.
    """
    from fastapi import FastAPI

    from openfactory.api.routes import router
    from openfactory.models import InterruptKind, RunWorkflow

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class _IdleWorker:
        def __init__(self) -> None:
            self.woke = False

        def wake(self) -> None:
            self.woke = True

    worker = _IdleWorker()
    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = recorder
    app.state.worker = worker

    # A run the user cancelled at the escalation decision: the gate decision
    # was answered with Cancel, the worker carried that into the graph, and
    # the runner marked the run cancelled.
    escalation = await store.create_run(
        RunCreate(task="Fix the lint", repo="owner/repo", workflow=RunWorkflow.IMPLEMENT)
    )
    interrupt = await store.create_interrupt(
        escalation.id,
        InterruptKind.GRAPH_DECISION,
        "QA gate keeps failing",
        body="The agent did not make the checks gate pass 1 time(s).",
        payload={"kind": "graph_decision", "choices": ["Continue", "Cancel"]},
    )
    await store.answer_interrupt(escalation.id, interrupt.id, "Cancel")
    claimed = await store.claim_next()
    assert claimed is not None and claimed.id == escalation.id
    await store.finish_run(
        escalation.id, RunStatus.CANCELLED, error="cancelled by user"
    )

    # A run the user cancelled without ever reaching escalation.
    elsewhere = await store.create_run(RunCreate(task="Something else"))
    await store.update_run(elsewhere.id, status=RunStatus.RUNNING)
    await store.finish_run(elsewhere.id, RunStatus.CANCELLED, error="cancelled by user")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        eligible = await client.get(f"/api/runs/{escalation.id}/resume-verification")
        assert eligible.status_code == 200
        assert eligible.json() == {"eligible": True}

        refused_before = await client.get(f"/api/runs/{elsewhere.id}/resume-verification")
        assert refused_before.status_code == 200
        assert refused_before.json() == {"eligible": False}

        response = await client.post(f"/api/runs/{escalation.id}/resume-verification")
        assert response.status_code == 202
        resumed = response.json()
        assert resumed["id"] == escalation.id
        assert resumed["status"] == RunStatus.QUEUED.value

        # The requeued run is active again, so resuming twice is refused.
        again = await client.post(f"/api/runs/{escalation.id}/resume-verification")
        assert again.status_code == 409
        ineligible = await client.post(f"/api/runs/{elsewhere.id}/resume-verification")
        assert ineligible.status_code == 409
        missing = await client.post("/api/runs/run_unknown/resume-verification")
        assert missing.status_code == 404
        missing_get = await client.get("/api/runs/run_unknown/resume-verification")
        assert missing_get.status_code == 404

    assert worker.woke is True
    row = await store.get_run(escalation.id)
    assert row is not None
    assert row.status is RunStatus.QUEUED
    assert row.resume_verify is True
    # The eligibility the cockpit sees follows the new status.
    assert await store.escalation_cancel_eligible(escalation.id) is True


async def test_system_diagnostics_endpoint(tmp_path: Path) -> None:
    from fastapi import FastAPI

    from openfactory.api.routes import router

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    await store.append_system_event("backend.boot", message="starting", data={"boot_id": "b"})
    await store.append_system_event("backend.ready", data={"boot_id": "b"})

    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/system/diagnostics")
        assert response.status_code == 200
        records = response.json()
        assert [record["kind"] for record in records] == ["backend.boot", "backend.ready"]
        assert records[0]["data"] == {"boot_id": "b"}

        filtered = await client.get(
            "/api/system/diagnostics",
            params={"kind": "backend.boot", "after_id": 0, "limit": 1},
        )
        assert filtered.status_code == 200
        assert [record["kind"] for record in filtered.json()] == ["backend.boot"]

        after = await client.get("/api/system/diagnostics", params={"after_id": 1})
        assert [record["kind"] for record in after.json()] == ["backend.ready"]
