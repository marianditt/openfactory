"""AI accounts: signing in and out, choosing models, and the API around them."""

import json
from pathlib import Path

import httpx
import pytest

from openfactory.accounts import AccountError, Accounts
from openfactory.agents.base import AgentRole
from openfactory.models import ModelChoice
from openfactory.presets import preset
from openfactory.sandbox import SandboxResult

OPUS = ModelChoice(account="claude-code", model="opus")
SONNET = ModelChoice(account="claude-code", model="sonnet")
LOGIN = "openfactory-account-claude-code"


class Programs:
    """Answers the harness commands the way the real programs do."""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.signed_in = True
        self.broken: set[str] = set()
        self.limited: set[str] = set()

    def build_command(self, _workspace, command, **options) -> list[str]:
        self.options = options
        return ["docker", "run", *command]

    async def run(self, _workspace, command, *, on_line=None, **_options) -> SandboxResult:
        self.commands.append(command)
        if command[:2] == ["claude", "auth"]:
            return SandboxResult(0, json.dumps({"loggedIn": self.signed_in}), "", [])
        if command[:2] == ["opencode", "models"]:
            return SandboxResult(0, "opencode/big-pickle\n", "", [])
        if "--model" not in command:
            return SandboxResult(0, "[]", "", [])
        model = command[command.index("--model") + 1]
        line = {"type": "assistant", "message": {"content": [{"type": "text", "text": "OK"}]}}
        if model in self.broken:
            line |= {"error": "invalid_request", "message": {"content": [{"text": "no such model"}]}}
        if model in self.limited:
            line |= {"error": "rate_limit", "api_error_status": 429}
        await on_line(json.dumps(line))
        return SandboxResult(1 if "error" in line else 0, "", "", [])


@pytest.fixture
def programs() -> Programs:
    return Programs()


@pytest.fixture
async def accounts(api_stack, programs: Programs, monkeypatch: pytest.MonkeyPatch) -> Accounts:
    accounts = Accounts(api_stack.settings, api_stack.store, sandbox=programs)
    accounts.docker = []

    async def docker(*arguments: str) -> int:
        accounts.docker.append(arguments)
        return 0

    monkeypatch.setattr(accounts, "_docker", docker)
    api_stack.app.state.accounts = accounts
    return accounts


async def test_a_sign_in_connects_the_account_and_chooses_models(accounts, programs) -> None:
    _, command = await accounts.login_command("claude-code", "Claude subscription")
    assert command[-3:] == ["claude", "auth", "login"]
    assert programs.options["interactive"]
    assert (LOGIN, "/account") in programs.options["volumes"]
    assert any("volume" in call and LOGIN in call for call in accounts.docker)

    assert await accounts.finish_login("claude-code")
    assert list(await accounts.store.get_logins()) == ["claude-code"]
    assert await accounts.quality() == "balanced"
    assert await accounts.store.get_agent_models(AgentRole.IMPLEMENTER) == [SONNET]
    assert await accounts.store.get_agent_models(AgentRole.IMPLEMENTATION_REVIEWER) == [OPUS]


async def test_an_abandoned_sign_in_connects_nothing(accounts, programs) -> None:
    programs.signed_in = False
    assert not await accounts.finish_login("claude-code")
    assert await accounts.store.get_logins() == {}
    assert await accounts.store.get_agent_models(AgentRole.IMPLEMENTER) == []


async def test_a_new_account_does_not_replace_models_the_user_chose(accounts) -> None:
    await accounts.store.set_login("opencode", "login")
    await accounts.store.set_login("claude-code", "login")
    await accounts.set_models(AgentRole.IMPLEMENTER, [OPUS])
    assert await accounts.quality() is None
    await accounts.finish_login("claude-code")
    assert await accounts.store.get_agent_models(AgentRole.IMPLEMENTER) == [OPUS]


async def test_disconnecting_signs_out_and_deletes_the_storage(accounts, programs) -> None:
    await accounts.finish_login("claude-code")
    await accounts.disconnect("claude-code")
    assert ["claude", "auth", "logout"] in programs.commands
    assert ("volume", "rm", "--force", LOGIN) in accounts.docker
    assert await accounts.store.get_logins() == {}


async def test_storage_that_cannot_be_deleted_is_reported(accounts, monkeypatch) -> None:
    async def docker(*arguments: str) -> int:
        return 1 if arguments[:2] == ("volume", "rm") else 0

    monkeypatch.setattr(accounts, "_docker", docker)
    with pytest.raises(AccountError, match="could not be deleted"):
        await accounts.disconnect("claude-code")


async def test_a_quality_level_contains_only_models_that_answer(accounts, programs) -> None:
    await accounts.store.set_login("claude-code", "login")
    programs.broken = {"haiku"}
    with pytest.raises(AccountError, match="Customize"):
        await accounts.set_quality("economical")
    assert await accounts.store.get_agent_models(AgentRole.PLANNER) == []
    await accounts.set_quality("best")
    assert await accounts.store.get_agent_models(AgentRole.PLANNER) == [SONNET]


async def test_a_used_up_model_can_still_be_chosen(accounts, programs) -> None:
    """It works again later, and the next entry covers the time until then."""
    await accounts.store.set_login("claude-code", "login")
    programs.limited = {"opus"}
    await accounts.set_models(AgentRole.IMPLEMENTATION_REVIEWER, [OPUS, SONNET])
    assert await accounts.store.get_agent_models(AgentRole.IMPLEMENTATION_REVIEWER) == [OPUS, SONNET]


@pytest.mark.parametrize("level", ["economical", "balanced", "best"])
def test_every_quality_level_covers_every_agent_and_account(level: str) -> None:
    for role, choices in preset(level).items():
        assert {choice.account for choice in choices} == {"opencode", "claude-code"}, role
        assert len(set(choices)) == len(choices)


async def test_the_api_shows_accounts_and_saves_model_lists(
    accounts, programs, api_client: httpx.AsyncClient
) -> None:
    listed = (await api_client.get("/api/accounts")).json()
    assert {item["name"]: item["connected"] for item in listed} == {
        "opencode": False,
        "claude-code": False,
    }
    await accounts.store.set_login("claude-code", "login")

    url = "/api/agents/implementation_reviewer/models"
    saved = await api_client.put(url, json={"models": [OPUS.model_dump(), SONNET.model_dump()]})
    assert saved.status_code == 200
    assert [choice["model"] for choice in saved.json()["models"]] == ["opus", "sonnet"]

    programs.broken = {"nope"}
    for body, status in (
        ([{"account": "claude-code", "model": "nope"}], 409),
        ([{"account": "opencode", "model": "opencode/x"}], 409),
        ([{"account": "unknown", "model": "x"}], 404),
        ([{"account": "claude-code", "model": "--dangerous"}], 422),
        ([OPUS.model_dump()] * 2, 422),
        ([], 422),
    ):
        assert (await api_client.put(url, json={"models": body})).status_code == status, body
    agents = {item["name"]: item for item in (await api_client.get("/api/agents")).json()}
    assert [choice["model"] for choice in agents["implementation_reviewer"]["models"]] == ["opus", "sonnet"]
    assert agents["implementation_reviewer"]["description"]


async def test_the_api_sets_a_quality_level_and_disconnects(
    accounts, api_client: httpx.AsyncClient
) -> None:
    assert (await api_client.put("/api/quality", json={"quality": "best"})).status_code == 409
    await accounts.store.set_login("claude-code", "login")
    assert (await api_client.put("/api/quality", json={"quality": "best"})).status_code == 200
    assert (await api_client.get("/api/config")).json()["quality"] == "best"
    models = (await api_client.get("/api/accounts/opencode/models")).json()
    assert [(model["id"], bool(model["note"])) for model in models] == [("opencode/big-pickle", True)]
    assert (await api_client.delete("/api/accounts/claude-code")).status_code == 204
    assert (await api_client.delete("/api/accounts/unknown")).status_code == 404


async def test_a_check_leaves_no_files_behind(accounts, api_stack) -> None:
    await accounts.store.set_login("claude-code", "login")
    assert await accounts.check(OPUS) is None
    directory: Path = api_stack.settings.agents_dir
    assert list(directory.iterdir()) == []


async def test_an_unknown_way_to_sign_in_starts_nothing(accounts: Accounts) -> None:
    with pytest.raises(AccountError, match="no such way"):
        await accounts.login_command("claude-code", "Telepathy")
