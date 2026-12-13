# ADR 0010 — Manifest, guided setup, and local connector plugins

- Status: Accepted; the agent-mode and demo-fixture parts are superseded by
  [ADR 0012](0012-test-factory-and-connectivity.md); generated-file locations are superseded by
  [ADR 0013](0013-openfactory-state-directory.md); guided CLI setup is superseded by
  [ADR 0018](0018-cockpit-driven-activation.md)
- Date: 2026-12-10

> Paths named below are historical. Everything generated now lives under `.openfactory/`, and the
> directory is gitignored rather than committed.

## Context

A new user should not have to read the repository to get a working factory. At the same time,
project choices (models, repository, ports, sandbox) must be reproducible and connectors must be
extensible without patching the core. Secrets must not live in the committed manifest.

## Decision

- **`openfactory.yaml` (`apiVersion: openfactory/v1`)** records non-secret project choices:
  runtime ports, model connector and aliases, repository connector/default branch, sandbox
  settings, and plugin path. Loading rejects an unknown `apiVersion`.
- **`.env`** holds secrets only (`LITELLM_MASTER_KEY`, upstream model keys, GitHub token). Setup
  writes it with `0600` permissions and preserves existing secret values on repeated activation.
- **Guided setup** was originally a Typer/Rich `openfactory init` command. It is now replaced by
  cockpit-driven activation (ADR 0018); the CLI only initializes, starts, and stops the stack.
  It renders `docker/litellm/config.yaml` from the selected model connector, creates the plugin
  directory, copies the Compose stack into the project, and points the stack at the install's
  build contexts when it runs from a checkout.
- **`openfactory up/down/status/doctor/logs/migrate`** wrap Docker Compose. `up` renders the
  gateway config, builds the sandbox image when the real agent is enabled and the image is
  missing, and starts the stack with a project name derived from the manifest.
- **`openfactory add connector model|repo <name>`** writes a documented Python scaffold into the
  plugin directory. At startup the backend imports each `*.py` plugin once; a broken plugin is
  logged and skipped. Plugins register through the same registries as built-ins.
- **`openfactory models connectors|render`** inspect the registry and re-render the gateway config.

## Consequences

- The same CLI is both the installer and the operator interface; Compose remains the runtime
  contract and can still be used directly by developers.
- Distributed images can replace the build contexts later without changing the manifest.
- A project directory is self-describing: commit `openfactory.yaml`, keep `.env` out of git.
- Plugin loading is local and opt-in. A plugin is trusted code with backend privileges, so the
  plugin directory must be writable only by the operator.
