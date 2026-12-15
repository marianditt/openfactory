#!/usr/bin/env bash
# Verify the sandbox boundary: the gateway must be reachable from the sandbox
# network. Public egress is reported but not treated as a hard failure because
# the current dogfood setup may allow dependency downloads in the same sandbox.
set -euo pipefail

NETWORK="${OPENFACTORY_SANDBOX_NETWORK:-openfactory-sandbox}"
IMAGE="${OPENFACTORY_SANDBOX_IMAGE:-openfactory-sandbox:dev}"
GATEWAY="${OPENFACTORY_SANDBOX_LITELLM_BASE_URL:-http://litellm:4000}"

fail=0

say() { printf '  %-42s %s\n' "$1" "$2"; }

echo "sandbox boundary check"
internal="$(docker network inspect "$NETWORK" --format '{{.Internal}}' 2>/dev/null || echo missing)"
if [[ "$internal" == "true" ]]; then
  say "network $NETWORK is internal" "ok"
else
  say "network $NETWORK is internal" "no (egress allowed)"
fi

if ! docker network inspect "$NETWORK" --format '{{range .Containers}}{{.Name}} {{end}}' | grep -q litellm; then
  say "litellm attached to $NETWORK" "FAIL"
  fail=1
else
  say "litellm attached to $NETWORK" "ok"
fi

if docker run --rm --network "$NETWORK" "$IMAGE" \
  curl -sf --max-time 5 "$GATEWAY/health/liveliness" >/dev/null 2>&1; then
  say "gateway reachable from sandbox" "ok"
else
  say "gateway reachable from sandbox" "FAIL"
  fail=1
fi

if docker run --rm --network "$NETWORK" "$IMAGE" \
  curl -sf --max-time 5 https://example.com >/dev/null 2>&1; then
  say "public egress" "reachable (allowed in current setup)"
else
  say "public egress" "blocked"
fi

if [[ "$fail" -ne 0 ]]; then
  echo "sandbox boundary check failed" >&2
  exit 1
fi
echo "sandbox boundary check passed"
