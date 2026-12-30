# Cockpit

The cockpit is the only user entry point. It is a dark control room: near-black
canvas, midnight-blue control surfaces, and a light blue glow that marks the
live/active element. It is a multi-page app, mobile-first, and it must always make
it obvious when a human decision is required.

## Navigation

Pages, reachable from a persistent navigation shell:

| Page | Route | Purpose |
| --- | --- | --- |
| Runs | `/` | Start a task, browse runs, jump into one. |
| Inbox | `/inbox` | Every pending interrupt across all runs. |
| Setup | `/setup` | Three steps from a new installation to the first run. |
| Settings | `/settings` | Links to accounts, repository, and agents; version and upgrade. |
| AI accounts | `/settings/accounts` | Connect accounts and see how much of each limit is used. |
| Repository | `/settings/repository` | Connect the repository and define its checks. |
| Agents | `/settings/agents` | Quality level, and the models of each agent under Customize. |
| Run detail | `/runs/:id` | One run: status, phases, steps with their files, changes, attention. |

- **Mobile (< lg)** — a fixed bottom tab bar with Runs / Inbox / Settings.
- **Desktop (>= lg)** — a left rail with the same destinations; the page content
  sits in a centered column.
- All pages scroll naturally. The shell keeps a sticky top bar.

Deep links work: the dev server and nginx both fall back to `index.html`.

## Setup

A new factory has no AI account and no repository, so it cannot run anything. The start page and a
banner lead to **Setup**, which opens one step after the other:

1. **Connect an AI account.** A window shows the provider's own sign-in in a terminal
   (`SignInWindow`). When an account has several ways to sign in, the window asks first.
2. **Connect your repository**, with a link to GitHub's token form that has the needed permissions
   filled in. The token is checked before it is saved, and never shown again.
3. **Choose the quality.** Balanced is preselected.

The same parts make up the settings pages, so every step can be repeated at any time. While setup
is incomplete, `POST /api/runs` returns guidance instead of creating a run.

There is nothing to set up for checks and tests: OpenFactory reads the project's own files.
The agents list the languages and tools a project needs in the project, so there is
nothing to set up for them either.

Disconnecting, starting a run from an issue, and replacing your own model choices ask first.

## Always know when you're needed

The factory pauses on interrupts; the cockpit is the only place to answer them. That
signal is persistent, never hidden behind a tab:

1. **Bottom tab badge (mobile)** — the Inbox tab carries a pulsing amber count.
2. **Left-rail callout (desktop)** — "N decisions waiting".
3. **Runs page banner** — "N decisions need you" above the composer.
4. **Run list chip** — a `needs you` label on any run awaiting input.
5. **Run page** — the attention card sits directly under the header, plus a floating
   "N decisions waiting — answer" button on mobile that scrolls to it.

These all derive from the same pending-interrupt query, so they appear and clear
together.

## Run detail

```
back · status · id · repo · cancel
task · issue · branch · sha
[ pull request card ]                   ← implement runs: number, state, branch, merged sha, Open, Reject, Sync
[ filed issues card ]                   ← plan runs: #number, title, plan-label chip, Open link
[ attention card + answer form ]        ← only while pending, else omitted
phase timeline (implement: prepare → orchestrator ⇄ {tester, implementer} → commit → rebase → checks → tests → implementation_reviewer → publish → pr_review → merge → done; plan: prepare → interview → clarify → confirm → file → done)
[ Steps | Changes ]                     ← segmented tabs
  steps: one entry per step, live; the open one shows its input, activity, output, and memory
  changes: unified diff with per-file stats
```

The run page derives the pipeline, the cards, and the affordances from `run.workflow`.
A plan run ends with its **filed issues** instead of a pull request: one row per issue
with its tracker number and title, the plan's label naming the group in the card
header, and each row linking out to the tracker. The
run list marks plan runs with a violet `plan` chip.

The **Cancel** button is shown while a run is queued, running, or waiting on input.
A queued or paused run stops the moment it is clicked; a running one turns into a
spinner-labeled **Cancelling…** (`Run.cancel_requested`) while the worker interrupts the
graph mid-phase and stops its sandbox — the status flips to `cancelled` within a few
seconds. The run list marks such runs with a `cancelling` chip.

A `pr_review` interrupt shows the PR link and the choices **Approve and merge** /
**Reject and close** as buttons (the API refuses anything else). A remark beside them is
posted as a comment on the pull request; the field says that it does not change the code. The payload's `destructive` list marks which choices render as danger
buttons. The card's **Sync** button refreshes PR state from GitHub without resuming
the run, and its **Reject** button closes the PR without merging — through the pending
review when there is one, or directly when the run already ended with the PR still open.

The steps and the diff live in a bounded, internally scrolling region so the page keeps
its place on mobile.

## Design language

| Token | Value | Use |
| --- | --- | --- |
| `void` | `#04060d` | page canvas |
| `midnight.950 → 500` | `#050912 → #27408c` | panels, control surfaces |
| `glow` | `#6f8cff` | active borders, focus rings, live indicators |
| `ink` | `#e7ebf7` | primary text |
| `ink.muted` / `ink.faint` | `#a7b0c9` / `#8089a6` | secondary text |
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
6. **Text is readable.** Nothing is smaller than 12 px, and secondary text keeps a contrast of at
   least 4.5:1.
7. **Plain words.** No page asks the user to know how OpenFactory works inside.
8. **Motion is quiet.** 150–300 ms fades/translations, one pulsing active phase, no bouncing.

## Components

- `ui/button`, `ui/input`, `ui/badge`, `ui/card` — shadcn-style copied primitives (cva + cn).
- `TopBar` — brand, version, and the way to an unfinished setup.
- `AppNav` (`SideNav`, `MobileNav`) — routed navigation with the pending badge.
- `Composer` — the dispatch surface, laid out for a phone first: the workflow switcher
  (Plan / Implement, Implement by default), then the input. Plan takes a typed task.
  Implement takes a typed task (the default) or, instead, a GitHub issue. Picking an
  issue asks, then starts an implement run for it; the workflow pulls the issue's content and
  the merged PR closes it. Actions sit on the right; ⌘/Ctrl + Enter starts the typed task.
- `IssuePicker` — the connected repository's open issues, newest first (number, title,
  labels, an external link); a confirmed pick starts `Issue #N: title` with the issue number.
- `RunList` — status dots, filters, a `needs you` chip, a `plan` chip for plan runs,
  relative timestamps.
- `PhaseGraph` — the run pipeline as a mobile-first, single-column timeline: one
  disclosure card per phase in workflow order (implement: prepare, orchestrator, tester,
  implementer, clarify, commit, rebase, checks, escalation, tests, implementation_reviewer, publish,
  pr_review, merge, done; plan:
  prepare, interview, clarify, confirm, file, done), each showing its icon, state
  as a visible word, and status line. The focused phase — active, waiting, or
  failed — opens by itself: its hint, current status and round, every visit with
  its messages, and, while the run can still proceed, each immediate transition as
  `condition → target` — for a pending clarify, only the one edge `return_to`
  names, so the card shows exactly where the answer goes; once the run has ended, the
  card says so instead of implying transitions that will never fire. Any other card opens on demand with
  the same details, so nothing is hover-only and nothing is dropped on narrow
  screens. The page scrolls to the focused phase on load and on every phase
  change until the reader scrolls manually (wheel, touch, or a navigation key);
  from then on a compact sticky bar shows the current phase with
  `Jump to current`, which hands control back to the run.
- `PullRequestCard` — PR number/state/branch/merged sha, an external link, a destructive
  reject action (close without merging), and a state sync action. Implement runs only.
- `IssuesCard` — the issues a plan run filed: tracker number, title, the plan's
  label chip in the header, and an
  external link per issue. Plan runs only.
- `steps/StepTimeline` — every step in order with its number, state, and duration, your task as step 0,
  and a **Run** entry for what belongs to no step. One entry is open at a time. The newest step opens by
  itself until the reader scrolls or opens a step; **Jump to current** follows the run again.
- `steps/StepDetails` — the open step:
  - **Input**: the files it was given, each with a link to the step it came from. A file that the activity
    of a finished agent never names is marked "possibly not read".
  - **Activity**: one block per attempt, with a tool's result behind its call.
  - **Output**: its message and the files beside it, with links to the steps that received them.
  - **Memory**: what the step added to and removed from its agent's memory.
- `steps/StepFiles` — one display per file type: a message as labelled fields, JUnit as failed tests, a
  diff, and Markdown. Everything else, also an invalid file, is plain text.
- `InterruptPanel` — typed interrupt cards: choice buttons for decisions (styled from the
  payload's `destructive` list), a free-text answer for the question kinds — a
  role-tagged `clarify` names its asker ("Answer the orchestrator…"), and a plan interview's
  `agent_question` keeps the generic form — and a PR link for
  review. A `blocked` card says when a used-up account works again and links to AI accounts;
  inbox cards link back to their run. The plan workflow's confirm decision rides
  the same choice-buttons card (`File the issues` / `Keep refining`), and the
  escalation decision's `Continue` / `Cancel` names the failing loop's `origin`. Every decision has an optional
  **remark** field that says where the remark goes.
- `setup/` — `AccountList`, `RepositoryForm`, `ChecksCard`, and `QualityPicker`, shared by Setup and
  the settings pages.
- `ModelList` — one agent's models in order: move, remove, add, save.
- `ui/dialog` — `Dialog` and `ConfirmDialog` on the browser's own `<dialog>`.
- `DiffPanel` — custom unified-diff viewer with per-file stats and line numbers.

## Realtime

`useRunEvents` opens `EventSource(/api/runs/{id}/events)` only on the run page. The server
replays stored events, then streams live ones. Reconnects use the browser's
`Last-Event-ID`; the hook also dedupes by event id. Relevant events invalidate the run,
inbox, and diff queries so the UI converges even if a stream is interrupted.

A step's files are never part of the stream, which only says that a step has something new. The page then
asks for the steps, or for the activity after the last entry it has, so a reconnect neither loses nor
repeats anything.

## Stack

React 19, TypeScript, Vite, Tailwind v3, TanStack Query, React Router,
`@xterm/xterm` (loaded only for the sign-in window), `lucide-react`. No component library runtime — primitives live in the repo.
