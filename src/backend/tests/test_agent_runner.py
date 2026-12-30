"""One agent's round: its view, its conversation, and its fallback models."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openfactory.accounts import Accounts
from openfactory.agents.base import AgentFailure, AgentRole, AgentSend
from openfactory.agents.runner import SandboxedAgent
from openfactory.agents.sessions import Sessions, reconcile
from openfactory.config import Settings
from openfactory.models import ModelChoice, RunCreate, RunStatus
from openfactory.sandbox import SandboxResult
from openfactory.store import Store

FREE = ModelChoice(account="opencode", model="opencode/big-pickle")
GO = ModelChoice(account="opencode", model="opencode-go/glm-5.4")
OPUS = ModelChoice(account="claude-code", model="opus")
DONE = 'OPENFACTORY_RESULT: {"status":"done","summary":"Raised x"}'

FILES = {
    "src/demo/app.py": "x = 1\n",
    "tests/test_app.py": "HIDDEN = True\n",
    "AGENTS.md": "the repository's own\n",
    "src/demo/CLAUDE.md": "nested instructions\n",
    "opencode.json": '{"theirs": true}',
    ".opencode/plugins/theirs.ts": "theirs",
    ".claude/settings.json": "{}",
    ".mcp.json": "{}",
    "openfactory.yaml": "apiVersion: openfactory/v1\napps:\n  demo:\n"
    "    path: src/demo\n    tests:\n      - tests/**\n",
}


def answer(choice: ModelChoice, text: str = DONE) -> tuple[int, list[str]]:
    if choice.account == "opencode":
        return 0, [json.dumps({"type": "text", "part": {"text": text}})]
    message = {"content": [{"type": "text", "text": text}]}
    return 0, [json.dumps({"type": "assistant", "message": message})]


def limited(choice: ModelChoice, seconds: float | None = 3600) -> tuple[int, list[str]]:
    """How each program reports that the account is out of allowance."""
    if choice.account == "opencode":
        error = {"type": "provider.limit", "message": "Usage exceeded", "status": 429}
        if seconds is not None:
            error["retryAfterMs"] = seconds * 1000
        return 1, [json.dumps({"type": "error", "error": error})]
    lines = []
    if seconds is not None:
        until = (datetime.now(UTC) + timedelta(seconds=seconds)).timestamp()
        info = {"status": "rejected", "resetsAt": until}
        lines.append(json.dumps({"type": "rate_limit_event", "rate_limit_info": info}))
    failed = {"type": "assistant", "error": "rate_limit", "api_error_status": 429}
    return 1, [*lines, json.dumps({**failed, "message": {"content": []}})]


def _in_conversation(line: str, command: list[str], number: int) -> str:
    """Every line names its conversation: the continued one, or a new one."""
    key, flag = ("session_id", "--resume") if command[0] == "claude" else ("sessionID", "--session")
    named = command[command.index(flag) + 1] if flag in command else f"conversation-{number}"
    return json.dumps({**json.loads(line), key: named})


class ScriptedSandbox:
    """Plays one scripted program run after another, and records them."""

    def __init__(self, *script) -> None:
        self.script = list(script)
        self.signed_in = True
        self.calls: list[dict] = []

    async def run(self, workspace: Path | None, command: list[str], *, on_line=None, **options):
        if workspace is None:  # housekeeping, such as deleting a conversation
            self.calls.append({"command": command, "workspace": None, **options})
            status = '{"loggedIn": true}' if command[0] == "claude" else '[{"id": "opencode"}]'
            return SandboxResult(0, status if self.signed_in else "[]", "", [])
        seen = {
            str(path.relative_to(workspace)): path.read_text(encoding="utf-8")
            for path in workspace.rglob("*")
            if path.is_file()
        }
        self.calls.append({"command": command, "workspace": workspace, "seen": seen, **options})
        step = self.script.pop(0)
        if callable(step):
            step = step(workspace)
        returncode, lines = step
        lines = [_in_conversation(line, command, len(self.rounds)) for line in lines]
        for line in lines:
            await on_line(line)
        return SandboxResult(returncode, "\n".join(lines), "", lines)

    @property
    def rounds(self) -> list[dict]:
        return [call for call in self.calls if call["workspace"]]


class Fixture:
    """An implementer with accounts, a workspace, and a scripted sandbox."""

    def __init__(self, tmp_path: Path) -> None:
        self.settings = Settings(
            _env_file=None,
            state_dir=tmp_path / "state",
            agent_proxy_url="http://backend:3128",
            agent_rate_limit_backoff=0,
            testing=True,
        )
        self.settings.ensure_dirs()
        self.store = Store(self.settings.db_path)
        self.workspace = tmp_path / "workspace"
        for rel, content in FILES.items():
            (self.workspace / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.workspace / rel).write_text(content, encoding="utf-8")
        self.events: list[tuple] = []

    async def start(self, *choices: ModelChoice, script=(), role=AgentRole.IMPLEMENTER) -> None:
        await self.store.init()
        self.store.steps.begin("run_1", role)
        for name in ("opencode", "claude-code"):
            await self.store.set_login(name, f"login-{name}")
        await self.store.set_agent_models({role: list(choices)})
        self.sandbox = ScriptedSandbox(*script)
        self.accounts = Accounts(self.settings, self.store, sandbox=self.sandbox)
        self.accounts.ensure_image = self._image
        self.agent = SandboxedAgent(
            self.settings, store=self.store, agent=role, accounts=self.accounts
        )

    async def _image(self, harness) -> str:
        return f"image-{harness.name}"

    async def emit(self, kind: str, message: str | None = None, data: dict | None = None) -> None:
        self.events.append((kind, message, data or {}))

    async def send(self, **fields):
        request = AgentSend(
            task="Raise x", brief="Raise x.", workspace=self.workspace,
            run_id="run_1", **fields
        )
        return await self.agent.send(request=request, emit=self.emit)

    def inbox(self, number: int, role: str = "implementer") -> str:
        frames = self.workspace / ".openfactory" / "run" / role / "frames"
        return (frames / f"{number:04d}-inbox.md").read_text(encoding="utf-8")


@pytest.fixture
def factory(tmp_path: Path) -> Fixture:
    return Fixture(tmp_path)


def model_of(call: dict) -> str:
    return call["command"][call["command"].index("--model") + 1]


def session_of(call: dict) -> str | None:
    """The conversation a round continues; None when it starts one."""
    command = call["command"]
    flags = ("--session", "--session-id", "--resume")
    return next((command[i + 1] for i, item in enumerate(command) if item in flags), None)


# ── the view ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("choice", [GO, OPUS], ids=["opencode", "claude-code"])
@pytest.mark.parametrize("returncode", [0, 1])
async def test_the_agent_works_in_its_view_and_only_its_changes_return(
    factory: Fixture, choice: ModelChoice, returncode: int
) -> None:
    """What the view hides cannot leak, and no repository file steers a program.

    A failed round keeps its edits for the next attempt.
    """

    def work(view: Path) -> tuple[int, list[str]]:
        (view / "src/demo/app.py").write_text("x = 2\n", encoding="utf-8")
        (view / ".openfactory/run/implementer/memory.md").write_text("R1: raised x")
        return returncode, answer(choice)[1]

    await factory.start(choice, script=[work])
    result = await factory.send()

    assert result.status == ("error" if returncode else "done")
    seen = factory.sandbox.rounds[0]["seen"]
    assert "src/demo/app.py" in seen
    assert "coding agent" in seen[".openfactory/skill.md"]
    hidden = set(FILES) - {"src/demo/app.py"}
    assert not hidden & set(seen)
    for rel in hidden:
        assert (factory.workspace / rel).read_text(encoding="utf-8") == FILES[rel]
    assert (factory.workspace / "src/demo/app.py").read_text(encoding="utf-8") == "x = 2\n"
    memory = factory.workspace / ".openfactory/run/implementer/memory.md"
    assert memory.read_text(encoding="utf-8") == "R1: raised x"


async def test_the_bulk_tool_gets_the_same_bounds_as_the_view(factory: Fixture) -> None:
    await factory.start(GO, script=[answer(GO)])
    await factory.send()
    mounts = {target: source for source, target in factory.sandbox.rounds[0]["volumes"]}
    scope = json.loads((Path(mounts["/factory:ro"]) / "scope.json").read_text(encoding="utf-8"))
    assert "tests/**" in scope["deny"]
    assert {".git/**", ".openfactory/**", "openfactory.yaml", "**/CLAUDE.md"} <= set(scope["deny"])


async def test_the_testers_view_follows_the_orchestrators_layout_change(factory: Fixture) -> None:
    decision = 'OPENFACTORY_RESULT: {"status":"done","delegate":{"role":"tester","brief":"Go."}}'

    def widen(view: Path) -> tuple[int, list[str]]:
        manifest = view / "openfactory.yaml"
        body = manifest.read_text(encoding="utf-8")
        manifest.write_text(body + "      - e2e/demo/**\n", encoding="utf-8")
        return answer(GO, decision)

    await factory.start(GO, script=[widen], role=AgentRole.ORCHESTRATOR)
    await factory.send()
    mounts = {target: source for source, target in factory.sandbox.rounds[0]["volumes"]}
    config = "".join(path.read_text("utf-8") for path in Path(mounts["/factory:ro"]).iterdir())
    assert "set_test_globs" in config
    assert "bulk_files" not in config

    def write(view: Path) -> tuple[int, list[str]]:
        (view / "e2e" / "demo" / "test_new.py").write_text("NEW = True\n", encoding="utf-8")
        return answer(GO)

    await factory.start(GO, script=[write], role=AgentRole.TESTER)
    assert (await factory.send()).status == "done"
    assert (factory.workspace / "e2e/demo/test_new.py").is_file()


async def test_a_container_gets_its_accounts_storage_and_the_proxy_only(factory: Fixture) -> None:
    await factory.start(OPUS, script=[answer(OPUS)])
    await factory.send()
    call = factory.sandbox.rounds[0]
    assert ("openfactory-account-claude-code", "/account") in call["volumes"]
    assert not any("opencode" in source for source, _ in call["volumes"])
    assert call["extra_env"]["HTTPS_PROXY"] == factory.settings.agent_proxy_url
    assert call["image"] == "image-claude-code"
    assert call["labels"]["openfactory.agent"] == "implementer"
    assert not any("KEY" in name or "TOKEN" in name for name in call["extra_env"])


async def test_a_broken_layout_stops_a_writer_but_not_the_orchestrator(factory: Fixture) -> None:
    manifest = factory.workspace / "openfactory.yaml"
    manifest.write_text(f"<<<<<<< ours\n{FILES[manifest.name]}=======\n", encoding="utf-8")
    await factory.start(GO)
    assert (await factory.send()).status == "error"
    assert factory.sandbox.calls == []

    decision = (
        'OPENFACTORY_RESULT: {"status":"done","delegate":{"role":"implementer","brief":"Fix it."}}'
    )
    await factory.start(GO, script=[answer(GO, decision)], role=AgentRole.ORCHESTRATOR)
    assert (await factory.send()).status == "done"


# ── the conversation ────────────────────────────────────────────────────────


@pytest.mark.parametrize("choice", [GO, OPUS], ids=["opencode", "claude-code"])
async def test_rounds_continue_one_conversation(factory: Fixture, choice: ModelChoice) -> None:
    await factory.start(choice, script=[answer(choice)] * 3)
    await factory.send()
    await factory.send(answer="Yes")
    await factory.send()
    assert [session_of(call) for call in factory.sandbox.rounds] == [
        None, "conversation-1", "conversation-1",
    ]  # fmt: skip
    assert "You are taking over" not in factory.inbox(2)


async def test_a_round_without_any_output_leaves_no_conversation(factory: Fixture) -> None:
    await factory.start(GO, script=[(1, []), answer(GO)])
    await factory.send()
    await factory.send()
    assert session_of(factory.sandbox.rounds[1]) is None
    assert "You are taking over" in factory.inbox(2)


async def test_a_new_sign_in_starts_a_new_conversation(factory: Fixture) -> None:
    """The old one may belong to another account."""
    await factory.start(OPUS, script=[answer(OPUS), answer(OPUS)])
    await factory.send()
    await factory.store.set_login("claude-code", "another-login")
    await factory.send()
    assert session_of(factory.sandbox.rounds[1]) is None
    assert "You are taking over" in factory.inbox(2)


async def test_closing_a_run_deletes_its_conversations(factory: Fixture) -> None:
    await factory.start(GO, script=[answer(GO)])
    await factory.send()
    await factory.agent.close_run("run_1")
    assert factory.sandbox.calls[-1]["command"][:3] == ["opencode", "session", "delete"]
    assert "conversation-1" in factory.sandbox.calls[-1]["command"]
    assert not Sessions(factory.settings).run_dir("run_1").exists()
    await factory.agent.close_run("run_1")  # closing twice is harmless


async def test_a_restart_keeps_only_the_conversations_that_can_continue(factory: Fixture) -> None:
    await factory.start(GO)
    finished = await factory.store.create_run(RunCreate(task="finished"))
    paused = await factory.store.create_run(RunCreate(task="paused"))
    await factory.store.finish_run(finished.id, RunStatus.SUCCEEDED)
    await factory.store.update_run(paused.id, status=RunStatus.NEEDS_INPUT)
    agents = factory.settings.agents_dir
    for name in (finished.id, paused.id, "run_nobody"):
        (agents / name / "implementer").mkdir(parents=True)
    report = await reconcile(factory.accounts)
    assert report["closed_runs"] == sorted([finished.id, "run_nobody"])
    assert [path.name for path in agents.iterdir()] == [paused.id]


# ── fallbacks ───────────────────────────────────────────────────────────────


async def test_a_used_up_model_hands_the_round_to_the_next(factory: Fixture) -> None:
    """The files stay, the new model learns about them, and nothing is retried."""

    def interrupted(view: Path) -> tuple[int, list[str]]:
        (view / "src/demo/app.py").write_text("x = half", encoding="utf-8")
        return limited(FREE)

    await factory.start(FREE, GO, OPUS, script=[interrupted, limited(GO), answer(OPUS)])
    result = await factory.send()

    assert result.status == "done"
    assert [model_of(call) for call in factory.sandbox.rounds] == [FREE.model, GO.model, "opus"]
    assert [session_of(call) for call in factory.sandbox.rounds] == [None] * 3
    last = factory.sandbox.rounds[-1]
    assert last["seen"]["src/demo/app.py"] == "x = half"
    assert "- `src/demo/app.py`" in factory.inbox(3)
    assert "Raise x." in factory.inbox(3)
    limits = await factory.store.get_limits()
    assert set(limits) == {FREE, GO}
    switches = [data for _, message, data in factory.events if "usage limit" in (message or "")]
    assert [data["model"] for data in switches] == [FREE.model, GO.model]


async def test_the_step_records_every_attempt(factory: Fixture) -> None:
    script = [limited(OPUS), answer(GO), (1, [])]
    await factory.start(OPUS, GO, script=script)
    await factory.send()
    await factory.send()

    (record,) = (factory.settings.db_path.parent / "runs" / "run_1").glob("*/step.json")
    attempts = json.loads(record.read_text(encoding="utf-8"))["attempts"]
    assert [(entry["account"], entry["outcome"]) for entry in attempts] == [
        ("claude-code", "limit"),
        ("opencode", "ok"),
        ("opencode", "crashed"),
    ]
    assert all(entry["started_at"] <= entry["ended_at"] for entry in attempts)


async def test_the_next_round_skips_a_used_up_model_until_it_is_back(factory: Fixture) -> None:
    await factory.start(FREE, OPUS, script=[limited(FREE), answer(OPUS), answer(OPUS), answer(FREE)])
    await factory.send()
    await factory.send()
    await factory.store.set_limit(FREE, datetime.now(UTC) - timedelta(seconds=1))
    await factory.send()
    assert [model_of(call) for call in factory.sandbox.rounds] == [
        FREE.model, "opus", "opus", FREE.model,
    ]  # fmt: skip


@pytest.mark.parametrize("seconds", [None, 0.01], ids=["unknown", "short"])
async def test_a_short_limit_is_waited_out_on_the_same_model(
    factory: Fixture, seconds: float | None
) -> None:
    await factory.start(GO, OPUS, script=[limited(GO, seconds), answer(GO)])
    assert (await factory.send()).status == "done"
    assert [model_of(call) for call in factory.sandbox.rounds] == [GO.model, GO.model]
    assert await factory.store.get_limits() == {}


async def test_a_limit_without_an_end_switches_after_the_retries(factory: Fixture) -> None:
    await factory.start(GO, OPUS, script=[limited(GO, None)] * 3 + [answer(OPUS)])
    assert (await factory.send()).status == "done"
    assert [model_of(call) for call in factory.sandbox.rounds] == [GO.model] * 3 + ["opus"]
    until = (await factory.store.get_limits())[GO]
    assert until > datetime.now(UTC) + timedelta(minutes=25)


async def test_no_model_left_blocks_until_the_earliest_is_back(factory: Fixture) -> None:
    await factory.start(GO, OPUS, script=[limited(GO, 7200), limited(OPUS, 3600)])
    result = await factory.send()
    assert isinstance(result, AgentFailure)
    assert result.status == "blocked"
    assert result.retry_at is not None
    assert abs(result.retry_at - datetime.now(UTC) - timedelta(hours=1)) < timedelta(minutes=1)


async def test_another_error_is_not_a_reason_to_switch(factory: Fixture) -> None:
    failure = json.dumps({"type": "error", "error": {"message": "boom", "status": 500}})
    await factory.start(GO, OPUS, script=[(1, [failure])])
    result = await factory.send()
    assert (result.status, result.error) == ("error", "boom")
    assert len(factory.sandbox.rounds) == 1


async def test_an_ended_sign_in_blocks_and_disconnects_the_account(factory: Fixture) -> None:
    line = json.dumps({"type": "error", "error": {"message": "expired", "status": 401}})
    await factory.start(GO, OPUS, script=[(1, [line])])
    result = await factory.send()
    assert result.status == "blocked"
    assert "sign in again" in result.error
    assert set(await factory.store.get_logins()) == {"claude-code"}


async def test_a_failure_without_a_login_asks_for_the_sign_in(factory: Fixture) -> None:
    """One program calls this "Model unavailable", which nobody would understand."""
    error = {"type": "provider.no-route", "message": "Model unavailable: opencode/x"}
    await factory.start(GO, script=[(1, [json.dumps({"type": "error", "error": error})])])
    factory.sandbox.signed_in = False
    result = await factory.send()
    assert result.status == "blocked"
    assert "sign in again" in result.error


async def test_without_an_account_the_round_is_blocked(factory: Fixture) -> None:
    await factory.start(GO)
    await factory.store.set_login("opencode", None)
    result = await factory.send()
    assert result.status == "blocked"
    assert result.retry_at is None
    assert factory.sandbox.calls == []


async def test_the_used_allowance_is_remembered_for_the_cockpit(factory: Fixture) -> None:
    info = {"status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.25}}}
    line = json.dumps({"type": "rate_limit_event", "rate_limit_info": info})
    code, lines = answer(OPUS)
    await factory.start(OPUS, script=[(code, [line, *lines])])
    await factory.send()
    [window] = await factory.store.get_usage("claude-code")
    assert (window.name, window.used) == ("5-hour limit", 0.25)
