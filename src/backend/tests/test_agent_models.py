"""Per-agent model selection: the store's persistence contract, what the
picker offers, and the API's preflight before anything is saved.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openfactory.models import ModelPreflight
from openfactory.store import Store


@pytest.fixture
async def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    return store


async def test_an_agent_model_is_saved_as_an_upsert(store: Store) -> None:
    # given a store with no model chosen for the implementer
    assert await store.get_agent_model("implementer") is None

    # when a model is chosen, then replaced
    await store.set_agent_model("implementer", "kimi-k3")
    await store.set_agent_model("implementer", "glm-5.3")

    # then the latest choice is the only one recorded, and only for that agent
    assert await store.get_agent_model("implementer") == "glm-5.3"
    assert await store.get_agent_model("reviewer") is None


async def test_an_agent_model_survives_a_reopen(tmp_path: Path, store: Store) -> None:
    # given a store with the implementer's model chosen
    await store.set_agent_model("implementer", "kimi-k3")

    # when a "backend restart" reconnects to the same database file
    reopened = Store(tmp_path / "openfactory.db")
    await reopened.init()

    # then the choice is still there
    assert await reopened.get_agent_model("implementer") == "kimi-k3"


async def test_a_model_is_preflighted_before_it_is_saved(
    api_stack, api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = api_stack.store
    checked: list[str] = []

    # given a catalog with two models, and a preflight that rejects one
    async def catalog(*args: object, **kwargs: object) -> list[str]:  # noqa: ARG001
        return ["glm-5.3", "kimi-k3"]

    async def reject(settings_: object, model: str, **kwargs: object) -> ModelPreflight:  # noqa: ARG001
        checked.append(model)
        return ModelPreflight(
            model=model,
            ok=False,
            reason="not_included",
            message="Model big-pickle isn't included in OpenCode Go.",
        )

    monkeypatch.setattr("openfactory.api.routes.connector_models", catalog)
    monkeypatch.setattr("openfactory.api.routes.preflight_model", reject)

    # when the cockpit sets a model the connector refuses
    rejected = await api_client.put(
        "/api/agents/implementer/model", json={"model": "big-pickle"}
    )

    # then the choice is refused with the provider's own reason, and nothing
    # is saved
    assert rejected.status_code == 409
    assert rejected.json()["detail"] == "Model big-pickle isn't included in OpenCode Go."
    assert checked == ["big-pickle"]
    assert await store.get_agent_model("implementer") is None

    # given a preflight that accepts the model
    async def accept(settings_: object, model: str, **kwargs: object) -> ModelPreflight:  # noqa: ARG001
        checked.append(model)
        return ModelPreflight(model=model, ok=True, reason="ok", message="ok")

    monkeypatch.setattr("openfactory.api.routes.preflight_model", accept)

    # when the cockpit sets it again
    accepted = await api_client.put(
        "/api/agents/implementer/model", json={"model": "glm-5.3"}
    )

    # then the choice is saved
    assert accepted.status_code == 200
    assert checked == ["big-pickle", "glm-5.3"]
    assert await store.get_agent_model("implementer") == "glm-5.3"


async def test_the_picker_offers_the_bindings_in_force(
    api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A catalog listing can lag or fail outright; the picker still offers
    what is actually in force, so the operator is never locked out of the
    current or default binding.
    """
    # given a catalog that hides both the current and the default model
    async def catalog(*args: object, **kwargs: object) -> list[str]:  # noqa: ARG001
        return ["glm-5.3"]

    monkeypatch.setattr("openfactory.api.routes.connector_models", catalog)

    # when the agents are listed
    listed = await api_client.get("/api/agents")

    # then every agent's picker carries its current and default binding
    # alongside the catalog
    assert listed.status_code == 200
    for agent in listed.json():
        model = agent["model"]
        assert model["current"] in model["available"]
        assert model["default"] in model["available"]
        assert "glm-5.3" in model["available"]


async def test_listing_the_agents_fetches_the_catalog_once(
    api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    # given a catalog that counts its calls
    calls: list[str] = []

    async def catalog(*args: object, **kwargs: object) -> list[str]:  # noqa: ARG001
        calls.append("fetch")
        return ["glm-5.3"]

    monkeypatch.setattr("openfactory.api.routes.connector_models", catalog)

    # when every agent is listed in one request
    listed = await api_client.get("/api/agents")

    # then the connector's offer was fetched once and shared, not per agent
    assert listed.status_code == 200
    assert {agent["name"] for agent in listed.json()} == {
        "implementer",
        "planner",
        "orchestrator",
        "tester",
        "reviewer",
    }
    assert calls == ["fetch"]


async def test_every_agent_carries_its_own_default_model(
    api_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each agent's card shows its own connector default — coder-class for
    the tester and the reviewer, the cheap preset for the planner and the
    orchestrator."""
    async def catalog(*args: object, **kwargs: object) -> list[str]:  # noqa: ARG001
        return []

    monkeypatch.setattr("openfactory.api.routes.connector_models", catalog)

    listed = await api_client.get("/api/agents")
    assert listed.status_code == 200
    by_name = {agent["name"]: agent["model"] for agent in listed.json()}
    assert by_name["implementer"]["default"] == "claude-opus-5"
    assert by_name["planner"]["default"] == "claude-haiku-5-5"
    assert by_name["orchestrator"]["default"] == "claude-haiku-5-5"
    assert by_name["orchestrator"]["current"] == "claude-haiku-5-5"
    for name in ("tester", "reviewer"):
        assert by_name[name]["default"] == "claude-opus-5"
        assert by_name[name]["current"] == "claude-opus-5"


async def test_config_lists_every_agent(api_client) -> None:
    """The config carries the roster behind `/api/agents` so a cockpit can
    route to every agent without the heavier skill/model payload."""
    config = await api_client.get("/api/config")
    assert config.status_code == 200
    assert set(config.json()["agents"]) == {
        "implementer",
        "planner",
        "orchestrator",
        "tester",
        "reviewer",
    }
