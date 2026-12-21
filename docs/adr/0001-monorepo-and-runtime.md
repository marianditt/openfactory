# ADR 0001 — Monorepo, modular monolith, OS-shaped platform

- Status: Accepted
- Date: 2026-12-10

## Context

OpenFactory must ship a cockpit, a Python backend, a LangGraph automation layer, a sandboxed
OpenCode runtime, a LiteLLM gateway, and eventually connector packages. Users need a guided path
from install to a working factory because the whole system is more than a pip package. The project
is meant to be extended by others.

## Decision

- One **monorepo**: `src/backend/` (Python), `src/cli/` (Go), `src/frontend/` (React/TS), `docker/`, `fixtures/`, `docs/`.
- The backend is a **modular monolith**: FastAPI + an in-process worker, with state, queue, events,
  repos, agents, and sandbox behind interfaces. Extract a worker process or swap backends later.
- Treat OpenFactory as an **integrated development factory** (a runtime + connectors + declarative
  manifests + a cockpit that operates it), not a single library.
- Ship the runtime via **Docker Compose**; the `openfactory` CLI (M1) wraps it and scaffolds
  connectors. A pip-installable core remains possible by extraction.

## Consequences

- Fast to build and reason about; one `docker compose up`.
- Clear seams for future splitting and for connector packages.
- The CLI becomes the primary UX for setup/upgrades; installer work is deferred.
