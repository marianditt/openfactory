# ADR 0008 — Multi-page cockpit with a persistent attention signal

- Status: Accepted
- Date: 2026-12-10

## Context

The first cockpit put everything on one screen: composer, run list, phase graph, stream,
interrupts, and diff in columns. That works on a wide monitor but is cramped and confusing on
a phone, where the user actually works. Because the factory pauses on interrupts, hiding the
"needs you" state behind a column or a tab is a correctness problem, not just polish.

## Decision

- Use **routed pages** instead of a single dashboard: `/` (runs), `/runs/:id`, `/inbox`,
  `/settings`. Deep links are first-class.
- **Mobile-first shell**: a fixed bottom tab bar on small screens; a left rail on large ones.
  Content scrolls naturally; the top bar stays sticky. `viewport-fit=cover` and safe-area
  padding handle notches/home indicators.
- **Persistent attention signal.** The pending-interrupt query drives a badge on the Inbox tab,
  a top-bar pill, a desktop callout, a runs-page banner, a per-run chip, and a run-page
  attention card with a floating "answer" button. It is visible on every page and clears
  everywhere when answered.
- The run page puts attention immediately under the header (never inside a tab) and uses
  bounded, internally scrolling stream/diff regions with Stream/Changes tabs.

## Consequences

- The cockpit is usable one-handed on a phone without hunting for pending questions.
- Routing adds a dependency (`react-router-dom`); the server must SPA-fallback to
  `index.html` (Vite and nginx already do).
- Desktop keeps the same destinations via the left rail; the old three-column dashboard is
  retired.
- New pages must reuse the shell so the attention signal can never be orphaned.
