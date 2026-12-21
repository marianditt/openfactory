"""The system diagnostics API: the boot and readiness events the operator
sees, filterable the way the cockpit pages through them.
"""

from __future__ import annotations


async def test_the_diagnostics_endpoint_lists_system_events(api_stack, api_client) -> None:
    store = api_stack.store

    # given a boot and its ready event
    await store.append_system_event("backend.boot", message="starting", data={"boot_id": "b"})
    await store.append_system_event("backend.ready", data={"boot_id": "b"})

    # when the diagnostics are read
    response = await api_client.get("/api/system/diagnostics")

    # then both events are listed, newest last
    assert response.status_code == 200
    records = response.json()
    assert [record["kind"] for record in records] == ["backend.boot", "backend.ready"]
    assert records[0]["data"] == {"boot_id": "b"}

    # when they are filtered by kind, and paged after the first
    filtered = await api_client.get(
        "/api/system/diagnostics",
        params={"kind": "backend.boot", "after_id": 0, "limit": 1},
    )
    assert filtered.status_code == 200
    assert [record["kind"] for record in filtered.json()] == ["backend.boot"]

    # then paging past the first yields only what follows it
    after = await api_client.get("/api/system/diagnostics", params={"after_id": 1})
    assert [record["kind"] for record in after.json()] == ["backend.ready"]
