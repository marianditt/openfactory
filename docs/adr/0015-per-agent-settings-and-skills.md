# ADR 0015 — Per-agent settings and operator-editable skills

- Status: Accepted; the operator-editable-skills half is superseded by
  [ADR 0028](0028-per-agent-views-sessions-and-clarify-routing.md) — skills are now
  factory-owned immutable constants, displayed read-only; per-agent model selection
  survives and extends to the relay's roles
- Date: 2026-12-12

## Context

The implementer's instructions lived hardcoded in `opencode/bundle.py`. Two problems:

1. With the checks gate in place (ADR 0014), the agent's *policy* matters: it must know it
   runs inside a factory, that the automation runs static checks for it, and that it should
   never burn turns running `pytest`/`ruff` itself. A policy buried in Python is invisible
   to the operator, who is the one accountable for it.
2. Settings had no per-agent structure. Today there is one agent in one workflow; the
   roadmap has many agents (reviewer, planner) in many workflows.

## Decision

- **The manifest gains a per-agent subsettings root**: `agents:` — a mapping of agent name
  to `AgentConfig`, extensible with more knobs (model alias, prompts) as agents are added.
  Today it holds one entry, `implementer`, whose `skill` is the markdown injected into every
  workspace. The skill is rendered as a literal YAML block, so `openfactory.yaml` shows it
  in full and it is editable in place.
- **The rendered-artifact pattern applies**, like the gateway config: `openfactory
  init`/`up` render `agents.<name>.skill` to `.openfactory/skills/<name>/SKILL.md` (the
  bind path is pre-created as the invoking user; Compose mounts it read-only at
  `/skills`). The backend's bundle writer injects that file, falling back to the built-in
  default when absent. Editing the rendered file applies on the next run; editing the
  manifest applies on the next `up`.
- **The default skill** tells the agent it operates inside OpenFactory; that committing,
  pushing, PRs, and static checks belong to the automation; and that it must never run
  checks or test suites itself — results arrive as a `<check_report>` to fix. The implementer
  agent definition and the implementation prompt carry the same policy.
- **`/api/config` exposes each agent's resolved skill** so the cockpit settings page can
  display it. Editing from the cockpit (a write endpoint) is a deliberate follow-up.

## Consequences

- The operator can read and change the agent's behavior policy without touching code:
  visible in `openfactory.yaml`, in `.openfactory/skills/`, and in the cockpit.
- The backend never reads the manifest at runtime (env-only, as before); skills reach it
  through the mounted render artifact, keeping the existing configuration flow intact.
- `save_manifest` uses a dumper that writes multiline strings as `|` blocks; round-trips
  preserve skill content exactly.
- Adding a future agent means adding a manifest entry and (later) its own config fields —
  no schema surgery on a single flat section.
