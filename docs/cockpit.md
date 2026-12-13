# Cockpit

The cockpit is the only user entry point. It is a dark control room: near-black
canvas, midnight-blue control surfaces, and a light blue glow that marks the
live/active element. It is a multi-page app, mobile-first, and it must always make
it obvious when a human decision is required.

## Navigation

Three pages, reachable from a persistent navigation shell:

| Page | Route | Purpose |
| --- | --- | --- |
| Runs | `/` | Dispatch a task, browse runs, jump into one. |
| Inbox | `/inbox` | Every pending interrupt across all runs. |
| Settings | `/settings` | Runtime, model connector, repo default, sandbox, PR review, keys. |
| Run detail | `/runs/:id` | One run: status, phases, live stream, changes, attention. |

- **Mobile (< lg)** — a fixed bottom tab bar with Runs / Inbox / Settings.
- **Desktop (>= lg)** — a left rail with the same destinations; the page content
  sits in a centered column.
- All pages scroll naturally. The shell keeps a sticky top bar.

Deep links work: the dev server and nginx both fall back to `index.html`.

## Always know when you're needed

The factory pauses on interrupts; the cockpit is the only place to answer them. That
signal is persistent, never hidden behind a tab:

1. **Bottom tab badge (mobile)** — the Inbox tab carries a pulsing amber count.
2. **Top bar pill** — "needs you" with a count (links to the inbox); "all clear" otherwise.
3. **Left-rail callout (desktop)** — "N decisions waiting / the factory is paused".
4. **Runs page banner** — "N decisions need you" above the composer.
5. **Run list chip** — a `needs you` label on any run awaiting input.
6. **Run page** — the attention card sits directly under the header, plus a floating
   "N decisions waiting — answer" button on mobile that scrolls to it.

These all derive from the same pending-interrupt query, so they appear and clear
together.

## Run detail

```
back · status · id · repo · cancel
task · issue · branch · sha
[ pull request card ]                   ← number, state, branch, merged sha, Open, Reject, Sync
[ attention card + answer form ]        ← only while pending, else omitted
pipeline (intake → clarify → code → commit → publish → review → merge → done)
[ Stream | Changes ]                    ← segmented tabs
  stream: live SSE event log (filterable)
  changes: unified diff with per-file stats
```

The **Cancel** button is shown while a run is queued, running, or waiting on input.
A queued or paused run stops the moment it is clicked; a running one turns into a
spinner-labeled **Cancelling…** (`Run.cancel_requested`) while the worker interrupts the
graph mid-phase and stops its sandbox — the status flips to `cancelled` within a few
seconds. The run list marks such runs with a `cancelling` chip, and the same command
exists in the terminal: `openfactory cancel [RUN_ID]`.

A `pr_review` interrupt shows the PR link and the choices **Approve and merge** /
**Reject and close** / **Leave open**; the reject choice renders as a destructive button.
The card's **Sync** button refreshes PR state from GitHub without resuming the run, and its
**Reject** button closes the PR without merging — through the pending review when there is
one, or directly when the run already ended with the PR left open.

The stream and diff live in a bounded, internally scrolling region so the page keeps
its place on mobile.

## Design language

| Token | Value | Use |
| --- | --- | --- |
| `void` | `#04060d` | page canvas |
| `midnight.950 → 500` | `#050912 → #27408c` | panels, control surfaces |
| `glow` | `#6f8cff` | active borders, focus rings, live indicators |
| `ink` | `#e7ebf7` | primary text |
| `ink.muted` / `ink.faint` | `#8d97b3` / `#5b6480` | secondary text |
| amber 400 | tailwind | attention / needs a human |
| emerald / rose | tailwind 400s | success / failure |

Rules:

1. **The canvas is almost black.** Depth comes from layered radial gradients and a faint
   blue grid, not from light backgrounds.
2. **Controls are midnight blue with a glow.** Buttons, inputs, and selected items use a
   vertical `midnight` gradient and a soft `shadow-glow`; primary actions glow hardest.
3. **Glow means alive.** Running phases pulse, the stream dot is green when live, the
   selected run gets a glowing left rail. Static content never glows.
4. **Amber means a human is required.** Attention affordances are amber, pulsing, and
   always reachable from the current page.
5. **Monospace for machines.** Run ids, branches, SHAs, logs, diffs, and model ids use the
   mono font; prose stays in Inter.
6. **Motion is quiet.** 150–300 ms fades/translations, one pulsing active phase, no bouncing.

## Components

- `ui/button`, `ui/input`, `ui/badge`, `ui/card` — shadcn-style copied primitives (cva + cn).
- `TopBar` — brand and the persistent "needs you / all clear" pill.
- `AppNav` (`SideNav`, `MobileNav`) — routed navigation with the pending badge.
- `Composer` — task, optional repo/issue, ⌘↵ dispatch.
- `RunList` — status dots, filters, a `needs you` chip, relative timestamps.
- `PhaseGraph` — React Flow pipeline: intake → clarify → code → commit → publish → review →
  merge → done. Providers without pull requests stop at commit.
- `PullRequestCard` — PR number/state/branch/merged sha, an external link, a destructive
  reject action (close without merging), and a state sync action.
- `LogStream` — SSE-backed, filterable, auto-scrolls only when pinned to the bottom.
- `InterruptPanel` — typed interrupt cards with textarea/quick choices and a PR link for review;
  inbox cards link back to their run.
- `DiffPanel` — custom unified-diff viewer with per-file stats and line numbers.

## Realtime

`useRunEvents` opens `EventSource(/api/runs/{id}/events)` only on the run page. The server
replays stored events, then streams live ones. Reconnects use the browser's
`Last-Event-ID`; the hook also dedupes by event id. Relevant events invalidate the run,
inbox, and diff queries so the UI converges even if a stream is interrupted.

## Stack

React 18, TypeScript, Vite, Tailwind v3, TanStack Query, React Router,
`@xyflow/react`, `lucide-react`. No component library runtime — primitives live in the repo.
