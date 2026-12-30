#!/usr/bin/env bash
# Dispatch a demo run against a locally running backend and follow it.
#
#   ./scripts/demo.sh
#   OPENFACTORY_DEMO_ANSWER="Yes, add a test" ./scripts/demo.sh   # answer automatically
#
set -euo pipefail

API="${OPENFACTORY_API:-http://localhost:8000}"
COCKPIT="${OPENFACTORY_COCKPIT:-http://localhost:5173}"
export TASK="${OPENFACTORY_DEMO_TASK:-Add a health check endpoint with a test}"

py() { python3 -c "$1"; }

run_json=$(curl -sf -X POST "$API/api/runs" \
  -H 'Content-Type: application/json' \
  --data "$(py 'import json,os; print(json.dumps({"task": os.environ["TASK"]}))')")

run_id=$(printf '%s' "$run_json" | py 'import sys,json; print(json.load(sys.stdin)["id"])')
echo "▸ dispatched $run_id"
echo "  cockpit: $COCKPIT"

answered=0
for _ in $(seq 1 240); do
  status=$(curl -sf "$API/api/runs/$run_id" | py 'import sys,json; print(json.load(sys.stdin)["status"])')

  if [ "$status" = "needs_input" ] && [ "$answered" -eq 0 ]; then
    read -r interrupt_id body < <(curl -sf "$API/api/runs/$run_id/interrupts" | py '
import sys, json
pending = [item for item in json.load(sys.stdin) if item["status"] == "pending"]
item = pending[0]
print(item["id"], " ".join(item["body"].split()))
')
    echo "  ? $body"
    if [ -n "${OPENFACTORY_DEMO_ANSWER:-}" ]; then
      body_json=$(py 'import json,os; print(json.dumps({"response": os.environ["OPENFACTORY_DEMO_ANSWER"]}))')
      curl -sf -X POST "$API/api/runs/$run_id/interrupts/$interrupt_id/respond" \
        -H 'Content-Type: application/json' --data "$body_json" >/dev/null
      echo "  ✓ answered automatically"
    else
      echo "  → answer it in the cockpit (or rerun with OPENFACTORY_DEMO_ANSWER set)"
    fi
    answered=1
  fi

  if [ "$status" = "succeeded" ]; then
    echo "  ✓ succeeded"
    curl -sf "$API/api/runs/$run_id/diff" | py 'import sys,json; print("  files:", json.load(sys.stdin)["files"])'
    exit 0
  fi
  if [ "$status" = "failed" ] || [ "$status" = "cancelled" ]; then
    curl -sf "$API/api/runs/$run_id" | py 'import sys,json; print("  ✗", json.load(sys.stdin)["error"])'
    exit 1
  fi
  sleep 1
done

echo "timed out waiting for the run" >&2
exit 1
