# Cockpit

The cockpit is the only user entry point. It is a dark control room: near-black
canvas, midnight-blue control surfaces, and a light blue glow that marks the
live/active element.

## Layout

```
┌ top bar ───────────────────────────────────────────────────────────────┐
│ brand · gateway · agent mode · stream state · pending count            │
├──────────────┬────────────────────────────────────┬────────────────────┤
│ composer     │ run header (task/status/actions)    │ attention          │
│              │ pipeline (LangGraph phases)         │  interrupt cards   │
│ run list     │ live stream (events + logs)         │ change             │
│              │                                     │  file list + diff  │
└──────────────┴────────────────────────────────────┴────────────────────┘
```

- **Left (320px)** — dispatch a task, then pick runs. Filters: all/active/attention.
- **Center** — status, the phase graph, and the live event stream.
- **Right (400px)** — pending interrupts for the selected run and the committed diff.
  With no run selected it shows the global interrupt inbox and runtime info.

Below `xl` the right column is hidden; the center remains usable.

## Design language

| Token | Value | Use |
| --- | --- | --- |
| `void` | `#04060d` | page canvas |
| `midnight.950 → 500` | `#050912 → #27408c` | panels, control surfaces |
| `glow` | `#6f8cff` | active borders, focus rings, live indicators |
| `ink` | `#e7ebf7` | primary text |
| `ink.muted` / `ink.faint` | `#8d97b3` / `#5b6480` | secondary text |
| emerald / amber / rose | tailwind 400s | success / attention / failure |

Rules:

1. **The canvas is almost black.** Depth comes from layered radial gradients and a faint
   blue grid, not from light backgrounds.
2. **Controls are midnight blue with a glow.** Buttons, inputs, and selected items use a
   vertical `midnight` gradient and a soft `shadow-glow`; primary actions glow hardest.
3. **Glow means alive.** Running phases pulse; the stream dot is green when live; selected
   runs get a glowing left rail. Static content never glows.
4. **Monospace for machines.** Run ids, branches, SHAs, logs, diffs, and model ids use the
   mono font; prose stays in Inter.
5. **Motion is quiet.** 150–300 ms fades/translations, one pulsing active phase, no bouncing.

## Components

- `ui/button`, `ui/input`, `ui/badge`, `ui/card` — shadcn-style copied primitives (cva + cn).
- `TopBar` — brand, model gateway, agent mode, SSE state, pending count.
- `Composer` — task, optional repo/issue, ⌘↵ dispatch.
- `RunList` — status dots, filters, relative timestamps.
- `PhaseGraph` — React Flow pipeline: intake → plan → clarify → code → commit → done.
- `LogStream` — SSE-backed, filterable, auto-scrolls only when pinned to the bottom.
- `InterruptPanel` — typed interrupt cards with textarea/quick choices.
- `DiffPanel` — custom unified-diff viewer with per-file stats and line numbers.

## Realtime

`useRunEvents` opens `EventSource(/api/runs/{id}/events)`. The server replays stored events,
then streams live ones. Reconnects use the browser's `Last-Event-ID`; the hook also dedupes by
event id. Relevant events invalidate the run, inbox, and diff queries so the UI converges even
if a stream is interrupted.

## Stack

React 18, TypeScript, Vite, Tailwind v3, TanStack Query, `@xyflow/react`, `lucide-react`.
No component library runtime — primitives live in the repo.
