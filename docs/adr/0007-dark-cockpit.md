# ADR 0007 — Cockpit is a dark, midnight-blue control room

- Status: Accepted
- Date: 2026-12-10

## Context

The cockpit is the only user entry point and will host long-running, sometimes autonomous work.
It must read as an operations console: calm at rest, obviously alive when work is running, and
unambiguous when it needs a human. The user asked for a very dark UI with midnight-blue controls
and a light glow.

## Decision

- Near-black canvas (`void #04060d`) with layered blue radial gradients and a faint grid for depth.
- Controls (buttons, inputs, selected items) use a vertical **midnight-blue** gradient with a soft
  glow (`shadow-glow`); primary actions glow hardest.
- A single `glow` accent (`#6f8cff`) marks what is **live**: running phases pulse, the stream
  indicator is green when connected, the selected run has a glowing left rail.
- Monospace for machine data (ids, branches, SHAs, logs, diffs, model ids); Inter for prose.
- Quiet motion: 150–300 ms transitions, no bouncing. Static content never glows.
- Layout is multi-page (Runs, Inbox, Settings, Run detail). Mobile uses a fixed bottom tab
  bar; desktop uses a left rail. The pending-interrupt signal is persistent in the shell
  (see ADR 0008) and the run page shows attention directly under the header.
- Stack: React + TS + Vite + Tailwind v3 + TanStack Query + React Router + `@xyflow/react`;
  primitives are copied in-repo (shadcn-style), no component-library runtime.

## Consequences

- Live vs. idle state is legible at a glance without reading text.
- The design tokens live in `src/frontend/tailwind.config.js`; new components must reuse `surface`,
  `control-shell`, `glow-text`, and the `glow` shadow scale for consistency.
- Accessibility relies on contrast and focus rings (`ring-glow`); glow is decorative, never the sole
  signal (status also has labels/icons).
