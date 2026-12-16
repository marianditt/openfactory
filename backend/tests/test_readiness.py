"""The worker's readiness gate must survive a flapping model gateway."""

from __future__ import annotations

import asyncio

import httpx

from openfactory.config import Settings
from openfactory.readiness import Readiness, RuntimeReadiness


async def test_gate_waits_for_a_settle_window_and_resets_on_failure() -> None:
    state = {"ready": True}

    async def probe() -> Readiness:
        return Readiness(True) if state["ready"] else Readiness(False, ("gateway down",))

    settings = Settings(_env_file=None, testing=True)
    gate = RuntimeReadiness(settings, probe=probe, settle_seconds=0.05, cache_seconds=0)

    assert (await gate.check()).ready is False  # first healthy poll only starts the clock
    await asyncio.sleep(0.06)
    assert (await gate.check()).ready is True

    state["ready"] = False
    failed = await gate.check()
    assert failed.ready is False
    assert failed.reasons == ("gateway down",)

    state["ready"] = True
    assert (await gate.check()).ready is False  # settle window starts over
    await asyncio.sleep(0.06)
    assert (await gate.check()).ready is True


async def test_a_broken_probe_blocks_runs_instead_of_crashing_the_worker() -> None:
    async def probe() -> Readiness:
        raise RuntimeError("probe exploded")

    settings = Settings(_env_file=None, testing=True)
    gate = RuntimeReadiness(settings, probe=probe, settle_seconds=0)
    status = await gate.check()
    assert status.ready is False
    assert "readiness check failed" in status.message


async def test_gate_caches_a_recent_probe() -> None:
    calls = 0

    async def probe() -> Readiness:
        nonlocal calls
        calls += 1
        return Readiness(True)

    settings = Settings(_env_file=None, testing=True)
    gate = RuntimeReadiness(settings, probe=probe, settle_seconds=0, cache_seconds=30)
    await gate.check()
    await gate.check()
    assert calls == 1


async def test_gateway_probe_uses_readiness_endpoint_with_master_key() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/health/readiness":
            return httpx.Response(200, json={"status": "ok"})
        return httpx.Response(503)

    settings = Settings(
        _env_file=None,
        agent_runtime="opencode",
        opencode_api_key="oc_test",
        repo_default="owner/repo",
        github_token="gh_test",
        litellm_base_url="http://litellm:4000/",
        litellm_master_key="sk_test",
    )
    transport = httpx.MockTransport(handler)
    gate = RuntimeReadiness(settings, transport=transport, settle_seconds=0)

    assert (await gate.check()).ready is True
    assert len(requests) == 1
    assert requests[0].url == httpx.URL("http://litellm:4000/health/readiness")
    assert requests[0].headers["Authorization"] == "Bearer sk_test"


async def test_unactivated_factory_keeps_runs_blocked_even_without_a_probe() -> None:
    settings = Settings(_env_file=None, repo_default=None, github_token=None)
    gate = RuntimeReadiness(
        settings,
        transport=httpx.MockTransport(lambda _: httpx.Response(200)),
        settle_seconds=0,
    )
    status = await gate.check()
    assert status.ready is False
    assert "not activated" in status.message


async def test_unhealthy_gateway_keeps_the_factory_not_ready() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "not ready"})

    settings = Settings(
        _env_file=None,
        agent_runtime="opencode",
        opencode_api_key="oc_test",
        repo_default="owner/repo",
        github_token="gh_test",
        litellm_base_url="http://litellm:4000",
    )
    gate = RuntimeReadiness(settings, transport=httpx.MockTransport(handler), settle_seconds=0)
    status = await gate.check()
    assert status.ready is False
    assert "HTTP 503" in status.message
