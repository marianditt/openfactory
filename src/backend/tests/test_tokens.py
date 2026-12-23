"""Per-run gateway tokens: issue, scope, and revoke — the database keeps
hashes only, never a key.

The forwarding proxy's behavior over these tokens lives in test_proxy.py;
this module owns the broker and the scoping contract itself.
"""

from __future__ import annotations

from pathlib import Path

from openfactory.config import Settings
from openfactory.connectors.models import KEY_MODELS, switch_model_id
from openfactory.store import Store
from openfactory.tokens import TokenBroker, token_hash


async def test_a_virtual_key_is_issued_scoped_and_revoked(tmp_path: Path) -> None:
    # given the gateway with per-run virtual keys over a fresh store
    settings = Settings(
        _env_file=None,
        sandbox_virtual_keys=True,
        db_path=tmp_path / "openfactory.db",
    )
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    broker = TokenBroker(settings, store)

    # when a run's implementer session is issued a key for one model
    key = await broker.issue("run_1", "factory-implementer", models=["implementer"])

    # then the key is virtual, and only its hash lands in the store
    assert key.key.startswith("ofk_")
    assert key.virtual is True
    row = await store.get_gateway_token(token_hash(key.key))
    assert row is not None
    assert row["run_id"] == "run_1"
    assert row["models"] == ["implementer"]
    assert await store.get_gateway_token(token_hash("ofk_not-a-real-token")) is None

    # when the run closes its session
    await broker.revoke(key)

    # then the key no longer opens the gateway
    assert await store.get_gateway_token(token_hash(key.key)) is None


def test_session_keys_cover_every_agent_and_the_switch_namespace() -> None:
    """One session key serves every agent's alias, plus the namespace the
    operator's model switch rides on."""
    assert switch_model_id("kimi-k3") == "switch/kimi-k3"
    assert KEY_MODELS == ["implementer", "planner", "orchestrator", "tester", "reviewer", "switch/*"]
