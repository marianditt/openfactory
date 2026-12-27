#!/usr/bin/env bash
# Verify the split sandbox boundaries:
#
#   agent network  — internal: no internet egress; the backend's host filter
#                    lets agents reach their AI provider only.
#   checks network — egress-enabled: dependency installs and the
#                    docker-in-docker sidecar's image pulls need it.
#
# Probes run from the gate image (it has curl; the minimal agent image
# deliberately does not) attached to each network in turn.
set -euo pipefail

AGENT_NETWORK="${OPENFACTORY_AGENT_NETWORK:-openfactory-agent}"
CHECKS_NETWORK="${OPENFACTORY_CHECKS_NETWORK:-openfactory-gate}"
PROBE_IMAGE="${OPENFACTORY_CHECKS_IMAGE:-openfactory-gate:dev}"
PROXY="${OPENFACTORY_AGENT_PROXY_URL:-http://backend:3128}"

fail=0

say() { printf '  %-46s %s\n' "$1" "$2"; }

probe() {  # probe <network> <url> [max-time]
  docker run --rm --network "$1" "$PROBE_IMAGE" \
    curl -sf -o /dev/null --max-time "${3:-5}" "$2" >/dev/null 2>&1
}

echo "sandbox boundary check"

# ── agent network ────────────────────────────────────────────────────────────
internal="$(docker network inspect "$AGENT_NETWORK" --format '{{.Internal}}' 2>/dev/null || echo missing)"
if [[ "$internal" == "true" ]]; then
  say "agent network $AGENT_NETWORK internal" "ok"
else
  say "agent network $AGENT_NETWORK internal" "FAIL (egress possible)"
  fail=1
fi

if docker network inspect "$AGENT_NETWORK" --format '{{range .Containers}}{{.Name}} {{end}}' 2>/dev/null \
  | grep -q backend; then
  say "backend attached to $AGENT_NETWORK" "ok"
else
  say "backend attached to $AGENT_NETWORK" "FAIL"
  fail=1
fi

# The host filter answers every other host with 403 and tunnels to the ones the
# AI providers need. The last pair of checks is the boundary itself.
if docker run --rm --network "$AGENT_NETWORK" "$PROBE_IMAGE" \
  curl -s -o /dev/null --max-time 10 --proxy "$PROXY" https://api.anthropic.com; then
  say "AI provider through the host filter" "ok"
else
  say "AI provider through the host filter" "FAIL"
  fail=1
fi

if docker run --rm --network "$AGENT_NETWORK" "$PROBE_IMAGE" \
  curl -s -o /dev/null --max-time 5 --proxy "$PROXY" https://example.com; then
  say "other hosts through the host filter" "FAIL (reachable)"
  fail=1
else
  say "other hosts through the host filter" "blocked"
fi

if probe "$AGENT_NETWORK" https://example.com; then
  say "public egress from the agent network" "FAIL (reachable)"
  fail=1
else
  say "public egress from the agent network" "blocked"
fi

# ── checks network ───────────────────────────────────────────────────────────
internal="$(docker network inspect "$CHECKS_NETWORK" --format '{{.Internal}}' 2>/dev/null || echo missing)"
if [[ "$internal" == "false" ]]; then
  say "checks network $CHECKS_NETWORK egress-enabled" "ok"
else
  say "checks network $CHECKS_NETWORK egress-enabled" "FAIL (internal: $internal)"
  fail=1
fi

if probe "$CHECKS_NETWORK" https://example.com; then
  say "public egress from the checks network" "ok (dependency pulls work)"
else
  say "public egress from the checks network" "FAIL"
  fail=1
fi

if [[ "$fail" -ne 0 ]]; then
  echo "sandbox boundary check failed" >&2
  exit 1
fi
echo "sandbox boundary check passed"
