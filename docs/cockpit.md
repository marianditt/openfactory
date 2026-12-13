# Cockpit

The cockpit is the only user entry point. It is a dark control room: near-black
canvas, midnight-blue control surfaces, and a light blue glow that marks the
live/active element. It is a multi-page app, mobile-first, and it must always make
it obvious when a human decision is required.

## Navigation

Four pages, reachable from a persistent navigation shell:

| Page | Route | Purpose |
| --- | --- | --- |
| Runs | `/` | Dispatch a task, browse runs, jump into one. |
| Inbox | `/inbox` | Every pending interrupt across all runs. |
| Setup | `/setup` | Activate the factory: connect or switch the repository and agent runtime. |
| Settings | `/settings` | Agent models, connector status, sandbox, PR review, keys. |
| Run detail | `/runs/:id` | One run: status, phases, live stream, changes, attention. |

- **Mobile (< lg)** — a fixed bottom tab bar with Runs / Inbox / Setup / Settings.
- **Desktop (>= lg)** — a left rail with the same destinations; the page content
  sits in a centered column.
- All pages scroll naturally. The shell keeps a sticky top bar.

Deep links work: the dev server and nginx both fall back to `index.html`.

## Activation and setup

A fresh factory boots disconnected: no repository and no agent runtime, so it cannot
run anything. Setup is the only place to change that, and it is repeatable — the
operator can switch the runtime or repository at any time without restarting the stack.

- **Factory status** shows two requirements: agent runtime and repository, each with a
  connected/not-connected state. The factory is ready only when both are connected.
- **Agent runtime** — pick a coding-agent runtime (OpenCode today; unavailable runtimes are
  marked *coming soon*), paste its API key, and the key is validated live before it is saved.
  Validation is a no-cost auth check (listing the connector's models), so connecting never
  depends on the preset model being billable — an OpenCode Go key connects fine even while
  the preset still points at the balance-billed Console endpoint.
  The key is write-only: it goes to `.openfactory/.env` and is never returned by the API.
  Saving or clearing it recreates only the model gateway so LiteLLM reads the new credential;
  the backend, cockpit, and run state keep running. *Replace key* and *Disconnect* are available
  once connected.
- **Model connector** — the preset the model gateway routes through; pick the one your OpenCode
  plan pays for (Console pay-as-you-go, Go subscription, or a custom OpenAI-compatible endpoint).
  Switching applies the preset's endpoint and default models (the implementer and the planner
  each follow their preset), persists the choice in the
  database, `.env`, and the manifest (so `openfactory up` re-renders the same gateway), and
  recreates only the gateway service. The model picker
  can change either agent's model afterwards and preflights each candidate model.
- **Repository** — enter `owner/name`, an optional default branch, and a repository token.
  The token is validated for read and push access before it is saved. *Switch repository* and
  *Disconnect* are available once connected.
- **Gating** — while either requirement is missing, an amber banner and a Runs-page prompt
  replace the composer, Inbox explains that nothing can pause yet, agent model switches are
  disabled, and `POST /api/runs` returns guidance instead of creating a run.
- Setup never exposes secrets, and an install configured before cockpit activation is adopted
  as connected on first boot.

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
[ pull request card ]                   ← implement runs: number, state, branch, merged sha, Open, Reject, Sync
[ filed issues card ]                   ← plan runs: #number, title, cluster chip, Open link
[ attention card + answer form ]        ← only while pending, else omitted
pipeline (implement: intake → … → merge → done; plan: intake → interview → clarify → confirm → file → done)
[ Stream | Changes ]                    ← segmented tabs
  stream: live SSE event log (filterable)
  changes: unified diff with per-file stats
```

The run page derives the pipeline, the cards, and the affordances from `run.workflow`.
A plan run ends with its **filed issues** instead of a pull request: one row per issue
with its tracker number, title, and cluster chip, each linking out to the tracker. The
run list marks plan runs with a violet `plan` chip.

The **Cancel** button is shown while a run is queued, running, or waiting on input.
A queued or paused run stops the moment it is clicked; a running one turns into a
spinner-labeled **Cancelling…** (`Run.cancel_requested`) while the worker interrupts the
graph mid-phase and stops its sandbox — the status flips to `cancelled` within a few
seconds. The run list marks such runs with a `cancelling` chip, and the same command
exists in the terminal: `openfactory cancel [RUN_ID]`.

A `pr_review` interrupt shows the PR link and the choices **Approve and merge** /
**Reject and close** / **Leave open** as buttons — no free-text field, because a review
is a deterministic action answered only with its defined choices (the API refuses
anything else). The payload's `destructive` list marks which choices render as danger
buttons. The card's **Sync** button refreshes PR state from GitHub without resuming
the run, and its **Reject** button closes the PR without merging — through the pending
review when there is one, or directly when the run already ended with the PR left open.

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
- `Composer` — workflow picker (Implement / Plan), task, optional repo/issue, ⌘↵ dispatch.
- `RunList` — status dots, filters, a `needs you` chip, a `plan` chip for plan runs,
  relative timestamps.
- `PhaseGraph` — React Flow pipeline per workflow: implement runs walk
  intake → clarify → code → commit → publish → review → merge → done (providers without
  pull requests stop at commit); plan runs walk
  intake → interview → clarify → confirm → file → done.
- `PullRequestCard` — PR number/state/branch/merged sha, an external link, a destructive
  reject action (close without merging), and a state sync action. Implement runs only.
- `IssuesCard` — the issues a plan run filed: tracker number, title, cluster chip, and an
  external link per issue. Plan runs only.
- `LogStream` — SSE-backed, filterable, auto-scrolls only when pinned to the bottom.
- `InterruptPanel` — typed interrupt cards: choice buttons for decisions (styled from the
  payload's `destructive` list), a free-text answer for agent questions, and a PR link for
  review; inbox cards link back to their run. The plan workflow's confirm decision rides
  the same choice-buttons card (`File the issues` / `Keep refining`).
- `DiffPanel` — custom unified-diff viewer with per-file stats and line numbers.

## Realtime

`useRunEvents` opens `EventSource(/api/runs/{id}/events)` only on the run page. The server
replays stored events, then streams live ones. Reconnects use the browser's
`Last-Event-ID`; the hook also dedupes by event id. Relevant events invalidate the run,
inbox, and diff queries so the UI converges even if a stream is interrupted.

## Stack

React 18, TypeScript, Vite, Tailwind v3, TanStack Query, React Router,
`@xyflow/react`, `lucide-react`. No component library runtime — primitives live in the repo.
