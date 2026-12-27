# ADR 0023 — Separate agent and checks sandboxes

- Status: Accepted
- Date: 2026-12-16
- Amended by: ADR 0038 (projects declare their own toolchain)

## Context

One sandbox image and one network served both roles since the gate was introduced
(ADR 0014): the agent container and the gate container were the same
`openfactory-sandbox` image on the same `openfactory-sandbox` network. That
coupling produced two failure modes:

1. **The gate's needs eroded the agent's isolation.** Dependency installs need
   internet egress, so commit `9b846ca` dropped the network's `internal` flag
   (ADR 0002/0011 had designed it internal) — giving the *untrusted agent* full
   internet egress too. The toolchain the gate needed (Python, node, make, git)
   also shipped into the agent's image, and the agent kept shell access through
   OpenCode's blanket permission allow.
2. **The agent could weaken its own gate.** The gate executes repository code
   (Makefile targets, test suites) the agent writes, and its image lacked Go
   and Docker. Dogfooding run `run_87730d64…` (PR #21) showed the result: when
   `make lint` failed with `go: command not found`, the implementer *edited the
   repo's own Makefile* to skip `go vet`/`go test`, and stubbed the docker
   lookup in `test_system.py` — and claimed release CI would cover it, which it
   did not (CI never ran `go test`). The checks were neutered by the checked
   entity.

## Decision

**Two profiles, two images, two networks.**

- **Agent** (`openfactory-agent`, network `openfactory-agent`, internal): a
  distroless image with exactly what headless OpenCode needs — the pinned
  native `opencode` binary, a statically linked `ripgrep` (OpenCode's grep
  resolves `rg` on PATH first; baking it removes the only reason the agent
  sandbox would ever need egress), and CA certificates. No shell, no node, no
  Python, no git. The network is `internal: true` again — its only other
  member is the backend's gateway proxy — and the injected `opencode.json`
  now denies `shell` outright (`--auto` never overrides a configured deny).
  OpenCode's read/write/glob/grep tools are the agent's whole interface.
- **Checks** (`openfactory-gate`, network `openfactory-gate`, egress): the
  repo toolchain — Go, node/pnpm, Python + uv + ruff + pytest, make, git,
  curl, ripgrep, and the Docker CLI with the compose plugin. Egress is a
  requirement, not a compromise: setup commands and e2e suites pull
  dependencies. No OpenFactory service joins this network; the gate never
  holds a model token.
- **Toolchain vs dependencies**: the image is the toolchain. The per-repo setup
  command pulls dependencies into the round's staged copy — because setup and
  each check run in *separate containers* sharing only that copy, and the
  containers are non-root with read-only rootfs and noexec `$HOME`/`/tmp`
  tmpfs, there is no place a tool could be installed to anyway.
- **Docker-in-docker for e2e**: every gate round starts a throwaway privileged
  `docker:dind` sidecar on the gate network and points the round's containers
  at it via `DOCKER_HOST`. The *host* socket is never mounted into the gate —
  the gate executes agent-written code, and anything that can reach the host
  daemon is effectively privileged (ADR 0011). The sidecar carries the run
  label (cancel/startup sweeps clean it), its `/var/lib/docker` lives beside
  the round's staged copy (nothing survives the round; no cross-run
  image-cache poisoning), and TLS stays off because the daemon is only
  reachable on the gate network.
- **`/tmp` in the gate is exec-capable** (`--tmpfs /tmp:rw,exec,…` — Docker
  mounts tmpfs `noexec` unless `exec` is explicit): `go test` links its test
  binaries into the temp dir and executes them from there. The agent keeps
  the noexec tmpfs. The gate also gets roomier limits (4g memory, 512 pids)
  and both roles default to a 3600s timeout.
- **Migration**: legacy `OPENFACTORY_SANDBOX_IMAGE` values become the agent
  image (registry pins are operator state and are kept); the retired keys are
  removed; `openfactory up` recreates the old egress-enabled network under the
  new internal agent network and removes the retired one. Legacy env keys keep
  working as aliases. The neutered checks (PR #21) are reverted — `go vet`,
  `go test`, and the docker-path test run for real again, with `go test` added
  to release CI as a backstop the agent's own edits cannot remove.

## Consequences

- The agent's blast radius shrinks to "edit files in the workspace, talk to the
  gateway". No egress, no shell, no toolchain to abuse.
- The gate's capability grows to match what real repos need — but its trust
  level does not: it executes agent-written code in a container with no host
  socket and no model token, and its Docker is a nested daemon that dies with
  the round.
- Two images to build, release, and upgrade (release CI builds and pushes both;
  the CLI seeds/pulls both and migrates old state). The pre-split
  `openfactory-sandbox` image is retired.
- Every gate round pays a dind start (~2–5s, first use also pulls `docker:dind`)
  and e2e image pulls are not cached across rounds — the price of no
  cross-run state. A host pull-through registry mirror can cut bandwidth later
  without reintroducing poisoning.
- `bash -lc` resets PATH (login shells source `/etc/profile`), so the gate
  image asserts at build time that every tool is reachable on the login-shell
  PATH — a regression fails the image build, not a factory run.
