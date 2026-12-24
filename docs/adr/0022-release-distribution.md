# ADR 0022 — Release distribution: pull-based stack, one Go CLI

## Status

Accepted (supersedes the "build from source" install path in ADR 0013's context; the state
directory layout itself is unchanged).

## Context

OpenFactory was only runnable from a source checkout: users needed Python + `uv` on the host,
and `openfactory up` built the backend, cockpit, and sandbox images locally. The factory
itself is cockpit-driven, so the host-side surface is small — but it existed as a Python/Typer
CLI with heavy dependencies (typer, rich, questionary, httpx) and drifted toward owning
setup logic that belongs to the backend.

Distribution goals:

1. A user installs with `curl | sh`; **Docker is the only runtime requirement** (Linux only).
2. `openfactory up` pulls pinned release images from ghcr.io — it never builds.
3. Every push to `main` is a release; upgrades are possible from the cockpit, and the
   cockpit shows the running version so an upgrade's success is visible.
4. Factory state lives at `<repo>/.openfactory/` in a checkout (dev) and under the XDG data
   home for installs (prod).
5. `reset`/`uninstall` remove everything — including root-owned leftovers — **without sudo**.

## Decision

- **One CLI, one binary.** The host CLI is a static Go binary (`src/cli/`, stdlib only,
  `CGO_ENABLED=0`, linux/amd64 + linux/arm64). The Python CLI is deleted; dev and prod run
  the same tool. Its commands are exactly: `up`, `down`, `status`, `doctor`, `reset`,
  `upgrade`, `uninstall` (+ `version`, `completion`). The cockpit owns everything else
  (cancellation lives there; logs are `docker compose logs`).
- **State resolution, single rule.** `--state-dir` / `OPENFACTORY_STATE_DIR`, then the
  checkout's `.openfactory/` when run inside one, then
  `${XDG_DATA_HOME:-~/.local/share}/openfactory`. A legacy `~/.openfactory` with a manifest
  is adopted when the XDG directory is uninitialized. The internal layout is unchanged from
  ADR 0013.
- **Pull-based release stack.** `src/cli/internal/assets/compose.yaml` (symlinked at the
  repository root) is the single template; `up` renders it into the state directory —
  pinning the published images in release mode, selecting local build contexts in dev —
  and release mode runs `docker compose pull` + `up -d`, dev mode `up --build`. CI renders
  the release asset through the CLI's renderer. Third-party images stay pinned inside the
  template.
- **Unified versioning.** One semver tags the CLI binary, the backend/cockpit/sandbox
  images, and the rendered Compose asset. CI derives the next version from Conventional
  Commits, tags, builds and pushes the images, attaches binaries + checksums + the rendered
  Compose file to the GitHub Release. The backend bakes its version in as
  `OPENFACTORY_VERSION` and reports it via `/api/health` and `/api/config` (the cockpit
  shows it in the top bar and Settings > System).
- **Cockpit-driven stack upgrades (v1).** `POST /api/system/upgrade` downloads the release's
  Compose asset into the state dir and starts a detached helper container — the backend
  image itself, which ships the Compose CLI — that pulls and recreates the stack. The
  helper outlives the backend container it replaces; the cockpit polls health until the new
  version answers. The host binary upgrades itself with `openfactory upgrade`
  (checksum-verified, atomic self-replace, then the new binary re-applies the stack).
- **No sudo, ever.** `up` pre-creates every bind-mount host path as the invoking user (the
  root-owned-`.openfactory/` failure mode becomes impossible). When root-owned leftovers
  exist anyway (older installs), `reset`/`uninstall` wipe them through a throwaway busybox
  container driven by the Docker daemon.
- **Skills seeding moved into the backend.** The skills mount is read-write and the backend
  seeds default `SKILL.md` files on startup; an operator's edit always wins. This removes the
  last piece of "render" logic the host CLI used to duplicate.

## Consequences

- Contributors need Go for the CLI; users need nothing but Docker.
- The gateway config seed (`src/cli/internal/assets/litellm-config.yaml`) must stay
  byte-identical to the backend's rendered default — `test_system.py` enforces it.
- The backend's gateway re-creation and the release Compose both interpolate the host state
  path (`OPENFACTORY_STATE_DIR` / `${PWD}`), pinned from inside the backend container.
- A cockpit "Upgrade" rolls the stack images only; the CLI binary notices separately
  ("run `openfactory upgrade`"). Auto-update is deliberately out of scope for v1.
- Connector scaffolding (`openfactory add connector`, `models render`) is gone: plugins are
  documented modules dropped into the plugins directory; the backend re-renders the gateway
  when connectors switch.
