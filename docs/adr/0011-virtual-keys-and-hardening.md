# ADR 0011 — Per-invocation LiteLLM keys and sandbox hardening

- Status: Accepted; the virtual keys are superseded by ADR 0035
- Date: 2026-12-10

## Context

Initially the sandbox received the LiteLLM master key. That key can call every model and
cannot be revoked per job. The sandbox also needed a hardening pass: explicit resource limits,
read-only root, no-new-privileges, and a network that can reach only the gateway.

## Decision

- The backend asks LiteLLM for a **short-lived virtual key** before each agent invocation
  (`POST /key/generate`) scoped to the `coder` and `planner` models, with a TTL and metadata
  (`run_id`, phase). It revokes the key after the invocation (`POST /key/delete`).
  **Update (2026-12-12):** with the planner agent removed, keys are scoped to `coder` only.
- Virtual keys require LiteLLM's key database. Compose runs a private Postgres sidecar
  (`litellm-db`) and sets `DATABASE_URL` on the gateway. The database is attached only to the
  default network, never to the sandbox network or the host.
- The virtual key is forwarded to `docker run` as `--env OPENFACTORY_LLM_KEY` **without the value**.
  Docker reads the value from the backend process environment, so the secret never appears in the
  sandbox's argv. The sandbox still sees only this scoped key.
- If virtual keys are disabled (`OPENFACTORY_SANDBOX_VIRTUAL_KEYS=0`), the backend falls back to
  the master key for local development and reports that in `/api/config`.
- The job container runs with:
  - a workspace-only bind mount, read-only root, tmpfs `/tmp`, `/run`, and `$HOME`;
  - non-root UID/GID, `--cap-drop ALL`, `no-new-privileges:true`, private IPC;
  - `--pids-limit`, `--memory`, `--memory-swap`, `--cpus`, `--ulimit`, and a wall-clock timeout;
  - the `openfactory-sandbox` network, which is `internal` and whose only other member is LiteLLM.
- `scripts/verify_sandbox.sh` checks the boundary: internal network, gateway reachable, public
  egress blocked.
- **Update (2026-12-16):** verified as designed again — after the interim
  single-sandbox period let the network go egress-enabled for gate dependency
  installs, the sandbox split
  ([ADR 0023](0023-separate-agent-and-checks-sandboxes.md)) restored the
  internal network for the agent and moved the gate to its own egress network.
  The socket rule this ADR states is why the gate gets docker-in-docker
  instead of the host socket: the gate runs agent-written repo code.

## Consequences

- A leaked sandbox key is scoped to two aliases and expires; it is not the master key.
- Agent invocations need the gateway to be reachable when the key is issued; gateway failures are
  surfaced as run errors instead of silently falling back.
- The backend must be able to revoke keys; a failed revoke is logged and the TTL remains the
  backstop.
- The Docker socket stays in the trusted backend container. Anything that can talk to it is
  effectively privileged.
