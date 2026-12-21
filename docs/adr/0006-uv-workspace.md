# ADR 0006 — Python is a uv workspace; backend is the first member

- Status: Accepted
- Date: 2026-12-10

## Context

We will eventually split protocol, connector SDK, and possibly the worker into packages, but M0 is a
single modular-monolith backend. We want one lockfile, one virtualenv, and fast local development
without prematurely creating many packages.

## Decision

- Root `pyproject.toml` defines a **uv workspace**; `src/backend/` is the first member.
- One `uv.lock` and one `.venv` at the repo root. Dev tooling is installed via
  `uv sync --all-packages --all-extras`.
- The cockpit stays a separate pnpm project under `src/frontend/`.
- Runtime packaging is per-directory Docker images; workspace layout is a development concern.

## Consequences

- Single install command and consistent versions across future shared packages.
- Extracting a package later is additive (add a member) rather than a repo reorganization.
- Consumers must run commands through `uv run`; `make` targets wrap the common ones.
