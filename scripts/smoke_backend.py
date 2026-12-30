#!/usr/bin/env python3
"""End-to-end smoke test against a running backend in test-factory mode.

    OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture \\
      uv run uvicorn openfactory.api.app:app --port 8000
    uv run python scripts/smoke_backend.py
"""

from __future__ import annotations

import sys
import time

import httpx

API = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"


def main() -> int:
    with httpx.Client(base_url=API, timeout=30) as client:
        health = client.get("/api/health").json()
        print(f"health: {health}")
        assert health["status"] == "ok"

        run = client.post("/api/runs", json={"task": "Add a health check with tests"}).json()
        run_id = run["id"]
        print(f"dispatched {run_id}")

        for _ in range(120):
            run = client.get(f"/api/runs/{run_id}").json()
            if run["status"] == "needs_input":
                interrupts = client.get(f"/api/runs/{run_id}/interrupts").json()
                pending = [item for item in interrupts if item["status"] == "pending"]
                assert pending, "needs_input without a pending interrupt"
                print(f"interrupt: {pending[0]['body']}")
                client.post(
                    f"/api/runs/{run_id}/interrupts/{pending[0]['id']}/respond",
                    json={"response": "Yes, add a test."},
                )
            if run["status"] in {"succeeded", "failed", "cancelled"}:
                break
            time.sleep(0.5)

        assert run["status"] == "succeeded", run
        diff = client.get(f"/api/runs/{run_id}/diff").json()
        assert diff["files"], "expected a non-empty diff"
        print(f"succeeded; files: {diff['files']}")
        print("smoke: ok")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
