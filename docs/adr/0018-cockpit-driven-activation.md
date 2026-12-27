# ADR 0018 — Cockpit-driven factory activation

- Status: Accepted; amended by ADR 0035 (AI accounts instead of a runtime and its key)
- Date: 2026-12-13

## Context

Setup used to be a guided `openfactory init` wizard in the CLI. It duplicated the cockpit's job,
split configuration between an interactive terminal and a web UI, and framed the factory as a
stack you configure before it runs. The operator wanted the opposite: the CLI only operates the
stack, and the cockpit is the single place to set up and activate the factory.

A factory that boots fully connected also hides the distinction between a stack that is running
and a factory that can actually do work. A fresh install has no repository and no coding-agent
runtime, so every function that depends on them must be unavailable until the operator connects
them.

## Decision

- **The CLI is lifecycle-only.** `openfactory up` initializes the factory on first run, then
  starts or updates the stack; `down`, `status`, `logs`, `doctor`, `reset`, and `cancel` remain.
  There is no guided setup in the CLI.
- **Setup lives in the cockpit.** A dedicated Setup page connects, replaces, or disconnects the
  repository and the agent runtime. Setup is repeatable; nothing requires a stack restart.
- **A fresh factory boots disconnected.** The bootstrap manifest records no repository; the
  generated `.env` has empty runtime and repository secrets. Functions that need a repository or
  runtime are disabled and guided back to Setup.
- **Readiness is derived, not stored as a flag.** The factory is ready when a repository and an
  agent runtime are both connected. `/api/config` exposes `ready`, the `missing` requirements,
  `runtime_connected`, `repo_connected`, and the available runtimes. Run creation and model
  switches are rejected with guidance while the factory is not ready.
- **Predefined agents are opinionated.** Users cannot add agents. The factory ships one
  implementer for its single workflow; the operator may change the model each agent runs on.
  Distinguish the three layers: the **coding agent** (the implementer), **agent models** (the
  model choice), and the **agent runtime** (OpenCode today, abstracted so other runtimes can be
  added). Connecting a runtime enables the predefined agents.
- **Model providers are presets, not a third connection.** Model connectors are recorded in the
  manifest and can be changed per agent; they do not gate readiness.
- **Secrets are write-only.** The API validates runtime keys and repository tokens live against
  the provider, writes them to `.openfactory/.env`, and never returns them. Non-secret setup
  state is persisted in SQLite (`factory_settings`).
- **Existing installs are adopted.** On startup the backend hydrates setup settings from SQLite,
  seeding it from an already-configured manifest and `.env` only when the database has no rows.
  An install configured before this change therefore appears connected.
- **Changes apply without a restart.** Model switches use the `switch/*` gateway wildcard
  (ADR 0016) and per-agent database rows. A runtime credential change recreates only the
  gateway service (through Compose, staying up to date with the `.env`), so the rest of the
  stack and any run state keep running. Repository changes update the cached settings the
  request handlers read.
- **Runtime connection validates the credential, not a model.** Connecting lists the
  connector's models — a no-cost auth check — instead of completing a chat against the preset
  model. A Go-subscription key with an empty balance therefore connects on the Console preset
  too; billability of a concrete model is the picker's per-model preflight, which relays the
  provider's own message. Without this the factory deadlocks: a non-billable preset model
  blocks the runtime connection, and model changes stay gated until the factory is ready.
- **The model connector is a cockpit preset.** Switching it (Console ↔ Go ↔ custom endpoint)
  applies the preset's endpoint and default coder model, persists the choice in the database,
  `.env`, *and* the manifest (so the next `openfactory up` renders the same gateway), then
  recreates only the gateway service. The single implementer follows the preset; the picker
  can change it afterwards.

## Consequences

- `openfactory up` is safe to re-run: it preserves cockpit-managed secrets and choices.
- A new install is explicit about what is missing; the cockpit never pretends the factory can
  run before it is activated.
- The OpenCode-specific runtime is behind a registry (`runtimes.py`), so adding Claude Code or
  another runtime later does not change the setup surface.
- Tests and local development can still inject a ready configuration directly; readiness derives
  from the same settings either way.
