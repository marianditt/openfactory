# ADR 0013 — Keep generated state in `.openfactory/`

- Status: Accepted
- Date: 2026-12-12

## Context

Guided setup generated files in several places at the project root: `openfactory.yaml`, `.env`, a
copied `compose.yaml`, `docker/litellm/config.yaml`, `openfactory_plugins/`, and `data/`. That made
a reset error-prone (users had to know every path), made generated files hard to tell apart from
source files, and required several unrelated `.gitignore` entries. It also risked colliding with a
project's own `data/`, `.env`, or `compose.yaml`.

## Decision

- Every file OpenFactory generates lives under a single `.openfactory/` directory:
  - `.openfactory/openfactory.yaml` — non-secret manifest
  - `.openfactory/.env` — secrets, mode `0600`
  - `.openfactory/compose.yaml` — copied Compose stack
  - `.openfactory/docker/litellm/config.yaml` — rendered gateway config
  - `.openfactory/openfactory_plugins/` — connector scaffolds
  - `.openfactory/data/` — SQLite database, checkpoints, mirrors, workspaces
- `.openfactory/` is gitignored as one entry.
- `openfactory reset` deletes the directory (with confirmation, or `--force`), and
  `--keep-data` preserves `data/`.
- Compose is always invoked as
  `docker compose -f .openfactory/compose.yaml --project-directory .`, so compose-file-relative
  paths resolve from the project root, not from inside `.openfactory/`. The CLI, Makefile, and docs
  use the same invocation.
- The canonical environment file is `.openfactory/.env`. A root `.env` remains readable for local
  development overrides and backward compatibility, but generated setup writes only the state
  directory.
- Code paths come from `openfactory.paths` rather than repeated string literals, so the layout has
  one definition.

## Consequences

- A full reset is one directory delete, and backups or inspection target one known directory.
- Source projects can keep their own `compose.yaml`, `.env`, `data/`, and `docker/` without
  OpenFactory overwriting them.
- Users upgrading from earlier builds can move their manifest and secrets into `.openfactory/` and
  run `openfactory up`; the cockpit adopts an already-configured install as connected. (Earlier
  builds asked them to re-run the removed `openfactory init`.) Lifecycle commands no longer read
  root-level generated files.
- `make` targets no longer require a separate init step; `openfactory up` initializes on first run. The generated stack file is
  the single entry point for Compose.
