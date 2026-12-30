# Architecture

This document describes OpenFactory's architecture as shipped. It is the source of truth
for how the pieces fit together.

## 1. Vocabulary

- **Cockpit** — the single user entry point. A React/TypeScript app for submitting work, watching
  progress, answering interrupts, and reviewing diffs/PRs. Agents never talk to the user directly.
- **Control plane / backend** — Python FastAPI service. Owns state, the job queue, the LangGraph
  worker, connectors, and the sandbox driver.
- **Run** — one unit of work: a task/issue against one repo. A run declares its **workflow** —
  `implement` (the coding pipeline) or `plan` (the interview-and-file-issues pipeline) — which
  selects the graph that executes it. A run moves through a state machine
  and may pause on an **interrupt**.
- **Agents (roles)** — the factory runs five: the **orchestrator**, **tester**, **implementer**, and
  **implementation reviewer** relay of the implement workflow, and the **planner** of the plan workflow. Each
  role has its own skill (its complete, factory-owned contract), its own models, its own
  view of the workspace, and its own persistent session per run — no agent ever continues
  another agent's conversation. The orchestrator is the relay's hub: both delegates run only
  when it routes to them, every completed round reports back to it, and it alone decides when
  the relay's work is committed. The orchestrator and the implementation reviewer read the full, up-to-date
  workspace — every change included, no `.git` — and never write a byte of it.
- **Interrupt** — a typed request for human input. The implement workflow rides three kinds:
  `clarify` (a role-tagged question whose answer returns to the asking agent), the decision kinds (`escalation`, `plan_confirm`, `pr_review`)
  (the escalation Continue/Cancel), and `pr_review`. The plan workflow keeps `agent_question` for
  its interview plus its own `plan_confirm` decision. Answering an interrupt resumes the run; all
  interrupts surface in the cockpit.
- **Layout manifest** — the repository's root `openfactory.yaml` and its `apps:` registry: one
  entry per app, naming the directory that owns its source and the repo-relative globs that name
  its tests. It is the one contract that classifies every path as source or test, and from it the
  factory derives each role's view of the workspace.
- **Connector** — an adapter to an external system (GitHub, Jira, AWS, Grafana…). Production ships
  the GitHub repo provider and the GitHub issue tracker; plugins can register more. The test
  factory adds a fixture provider and a fake tracker, which
  production never registers. Connectors are selected by configuration, not hardcoded, and the repo
  under work is a per-run parameter.
- **Issue tracker** — the connector work is *filed* on. Exactly like a repo connector is the source
  of code, an issue tracker is the destination of planned work: the plan workflow depends on the
  `IssueTracker` protocol, never on GitHub, so Jira/Azure-style trackers can register later without
  touching the graph.
- **AI account** — an account at a model provider, connected through the provider's own program.
  Agents use the accounts' models in the order the user chose. See [`ai-accounts.md`](ai-accounts.md).
- **Harness** — the adapter to one such program. Only adapters know its name, command line, hosts,
  and output.
- **Sandbox** — an ephemeral container with a per-role profile. The *agent*
  sandbox runs a provider's program headless: a minimal image on an internal network.
  The *checks* (gate) sandbox runs repo toolchains: a full image on an
  egress-enabled network, with a per-round docker-in-docker sidecar.
- **Host filter** — the agents' only way out. It tunnels TLS to the hosts the adapters list and
  refuses everything else.

## 2. Components

```
Cockpit ──REST + SSE──▶ Backend ──SQLite──▶ runs / events / interrupts / LangGraph checkpoints
                          │
                          ├─ Worker (1 job at a time) ──▶ LangGraph graph (per workflow)
                          │                                  │
                          │                                  ├─ AgentRunner, one per role
                          │                                  │   (orchestrator | tester | implementer |
                          │                                  │    implementation reviewer; planner for plan runs;
                          │                                  │   test: Fake*Agent)
                          │                                  ├─ GateRunner (checks container; test: FakeGate)
                          │                                  ├─ RepoProvider (GitHub: clone/PR + issue pull/list; test: fixture)
                          │                                  └─ IssueTracker (plan runs; GitHub; test: fake)
                          │
                          ├─ SandboxDriver ──docker run──▶ agent sandbox (minimal image, internal network,
                          │                                one conversation per (run, agent))
                          │                          └──▶ gate sandbox (project's tools image, egress network,
                          │                                dind sidecar for e2e)
                          │
                          └─ Host filter (in-process) ◀── agent sandbox ──TLS──▶ AI providers
```

### Backend (modular monolith)

One Python process hosts the API and a background worker. State and the queue are behind
interfaces so we can split the worker or swap SQLite for Postgres/Redis later. With one job at a
time, this is simple and adequate.

- `config` — environment-driven settings.
- `db` / `store` — SQLite schema and repositories (runs, events, interrupts).
- `events` — append-only event log + in-process pub/sub for SSE.
- `worker` — claims queued runs, executes/resumes the graph, marks results.
- `scheduling` — computing time, scheduling time, and the late-joiner rule (ADR 0042).
- `automation` — LangGraph state, one graph per workflow (`build_graph` for `implement`,
  `build_plan_graph` for `plan`), and the runner, which dispatches on `run.workflow`.
- `agents` — the sandboxed AgentRunner, one per role, with the skills, the run dossier, the result
  protocol, and one conversation per (run, agent).
- `accounts` — connected AI accounts: sign-in, storage, models, quality levels.
- `harnesses` — one adapter per program behind the `Harness` protocol.
- `presets` — the default models of the quality levels.
- `terminal` — the sign-in window's connection to the program.
- `egress` — the agents' host filter.
- `layout` — the workspace layout contract: the root `apps:` registry, its validation at
  `prepare`, and the source/test classification every view is derived from.
- `views` — role-specific workspace projections built from the manifest: the paths each role
  sees, the paths its written changes may touch, and the allow/deny policy the injected bulk
  filesystem tool enforces.
- `checks` — the static-checks gate: spec resolution, per-repo discovery, and
  the containerized gate runner. Plan runs skip it entirely.
- `quality` / `quality_scan` — the factory's quality gate (ADR 0039): the scanner that runs Lizard
  and jscpd in the `openfactory-quality` image without network, and the gate that stages one
  copy per role view (tests and source apart) and reports the findings.
- `gate_reports` — every gate round as files in the orchestrator's part of the run dossier: the
  complete output of each step and a record of how it ended (ADR 0043). State, events, and inboxes
  only name the round.
- `toolchain` — the project's own tools, installed once per list into an image for the checks.
- `testing` — test-only FakeAgent, FakePlannerAgent, FakeOrchestratorAgent, FakeTesterAgent,
  FakeImplementationReviewerAgent, FakeGate, fixture repo
  provider, fake issue tracker, and the explicit test-mode installer.
  Production code never imports it unless `Settings.testing` is on.
- `sandbox` — Docker invocation with security flags; labels every container it
  manages for the startup reconciler.
- `connectors` — repo providers (GitHub plus the shared local-directory base) and issue trackers
  (`IssueTracker` protocol + registry, GitHub built in), plus the local plugin registry.
- `paths` / `manifest` — canonical state layout and the manifest schema. The
  lifecycle CLI is a separate Go module in `src/cli/`; connector scaffolding ships
  as a documented template instead of generated code.
- `system` — release version reporting and cockpit-driven stack upgrades.
- `setup` / `readiness` — cockpit-driven activation: the repository connection, and whether the
  factory can accept work.
- `api` — FastAPI routes + SSE.

### Packaging

The repo is a single **uv workspace** rooted at `pyproject.toml`; `src/backend/` is the first
member. This keeps one lockfile and one virtualenv for local development while leaving room to
extract shared packages (protocol, connector SDK) without moving the world. The root
`openfactory.yaml` declares the same layout contract OpenFactory enforces on the repositories it
runs: the `apps:` registry maps each app's source directory and test files — the backend
(`src/backend`, tests `src/backend/tests/**`), the CLI (`src/cli`, tests
`src/cli/**/*_test.go`), and the cockpit (`src/frontend`, tests
`src/frontend/src/**/*.test.{ts,tsx}`). The cockpit is a separate pnpm project under `src/frontend/`.
Runtime is packaged with Docker images built from each directory.

### Cockpit

Single-page app. TanStack Query owns server state; SSE pushes live events. A timeline shows the
run's phases. Interrupts render as typed cards. A small unified-diff viewer shows changes.

The visual language is a dark control room: a near-black canvas, midnight-blue control surfaces, and
a light-blue glow reserved for what is live. The cockpit is the *only* user entry point. Layout,
tokens, and component inventory: [`cockpit.md`](cockpit.md).

## 3. Request lifecycle

A run begins one of three ways: a typed prompt (the cockpit's composer), a **selected
GitHub issue** (the picker; ADR 0025), or — for a run the human cancelled at the
escalation decision — a verification-only resume (ADR 0024). The first two dispatch
through `POST /api/runs`; the third re-enters the cancelled run's checkpoint.

1. The user dispatches from the cockpit → `POST /api/runs`: either a typed task, or —
   from `GET /api/issues`, the connected repository's open issues — a selected issue
   (the dispatch carries the issue number and a short label task like
   `Issue #12: Stream the report API`).
2. Backend inserts a `queued` run and emits `run.created`.
3. Worker claims it (atomically `queued → running`, lowest scheduling time first) and emits
   `run.status` + `phase.started`. The run may yield between graph nodes (see the state machine).
4. LangGraph runs the implement graph
   `prepare → orchestrator ⇄ {tester, implementer} → commit → rebase → checks → quality → tests → implementation_reviewer → publish → pr_review → merge → done`
   (with `clarify` and `escalation` as the pause points between). Every node checks cancellation
   on entry, so there is no separate guard phase. For an issue-driven run, `prepare` pulls the
   issue's content with the backend-owned token — the agents have no GitHub access — and that
   content, not the label task, is what the relay works from; a provider that cannot resolve the
   reference fails the run rather than downgrading it to the label. `prepare` also loads and
   validates the workspace's layout manifest — the root `apps:` registry — before any agent
   sees the workspace: a declared app that does not exist, overlapping declarations, or a path
   under the source root that no app maps fails the run with the app path and the offending
   glob. From the same registry it freezes one repository listing per view: the full listing for
   the read-only roles, the listing minus every declared test path for the implementer, and the
   declared test paths alone (plus the scaffold directories they anchor under) for the tester.
5. `orchestrator` — the read-only **orchestrator** is the hub every round flows
   through: it receives the task or issue, failed gate reports, implementation reviewer feedback,
   rebase-conflict reports, and — after every delegate round — that delegate's
   report-back (its role, the summary the agent authored, and its changed paths
   as the factory derived them from the workspace's before/after diff), beside a
   repository listing recomputed from the live workspace each round, so it sees
   the code base as it stands, including the tester's and the implementer's
   changes. It returns a validated `DelegateDecision` naming one of three
   routings: a delegate round for `tester` or `implementer` (with a non-empty
   brief that is that role's whole round-specific input), or `commit` — the
   relay's completion signal, carrying the structured `CommitDecision` (commit
   message, `patch`/`minor`/`major` version impact, merge-request title and
   description) that the automation, never an agent, applies. The orchestrator
   routes and relays only — apart from the interface between the delegates (ADR 0045), it never
   authors architecture, acceptance criteria,
   code, or tests. An unshaped decision gets one correction round in that role's
   own session, then escalates to the human rather than failing the run — no
   decision is ever guessed from a malformed line. A brief may name
   relevant paths (including test or source paths) as pointers; only file
   content is gated by role views, not path mentions. A `commit` decision while
   a rebase conflict is unresolved is never executed: the round is uncounted and
   escalates to the human at once (origin `conflict_ignored`) — the conflict
   stays in place for the orchestrator to delegate properly. A fresh change delegates to the tester
   first, then to the implementer, on TDD order; when both delegates' work is
   complete, the orchestrator commits it. Raw reports and delegate results
   reach only the orchestrator, the human's decision, and the event stream.
6. `tester` — the **tester** writes, from the orchestrator's brief alone and before any
   implementation exists, the tests that would falsify a buggy implementation of it: it
   creates, updates, and deletes test files at the paths the manifest declares as tests, and
   the tests' tool file `mise.test.toml`. Its listing carries only those paths, the names of the
   project's tools, and the check commands, so no source crosses into its session.
   Its changed files are never its to report: the node diffs the workspace before and
   after the round (factory-managed furniture excluded) and validates the derived set
   against the declared test globs — a path outside them is never accepted and
   escalates to the human at once, uncounted, naming it — and a round that only asks
   is guarded the same way, so a rogue write before
   the question cannot slip through. The tests ride the run's single commit like any
   other workspace change, and every completed round reports back to `orchestrator`:
   its summary — the context the hub and any follow-up round need — beside the
   derived changed paths. A conflict-resolution round is the one exception to the
   return: it ends by continuing the stopped rebase directly (the automation stages
   the resolutions), so no commit can bypass an unresolved conflict.
7. `implementer` — the **implementer** codes from its own relayed brief, behind the information
   barrier: every declared test path and `mise.test.toml` are outside its view — excluded from its
   listing and absent from its container (see the security model) — and it never learns the check
   commands. It owns the project's tool file, `mise.toml`. Its prompt carries
   only the brief; the orchestrator's and tester's conversations never cross roles with it.
   Its changed files are derived from the same before/after diff — never reported — and a
   derived change at a declared test path (outside its view) escalates to the human at
   once, uncounted, the mirror of the tester's guard. Like the tester, every completed round returns to
   `orchestrator` with its summary and the derived changed paths — the implementer never
   commits its own work; the orchestrator decides when the relay's work is complete.
8. Any relay agent may ask **at most one question per round**. The tester and the implementer ask
   the orchestrator: the question stays open in its inbox, through everything else that happens,
   until the asker has its next brief, and no commit is accepted before that (ADR 0045). The
   orchestrator and the implementation reviewer ask the human. For them the `clarify` node calls LangGraph `interrupt()` with `kind: clarify`, the
   question, `agent` (who asked), and `return_to` (the asking role's node); the run becomes
   `needs_input` and the interrupt is stored/emitted. The worker stops.
9. Cockpit shows the card; user answers → `POST /api/runs/{id}/interrupts/{iid}/respond`.
   Backend marks the interrupt answered, re-queues the run for resume. The worker calls the graph
   with `Command(resume=answer)`; `clarify` routes the answer back to the asking role's own
   session — the same send, the same conversation — and the answer appears in that agent's
   next prompt, and later in the implementation reviewer's (ADR 0040). A clarify never escalates and never counts as an attempt.
10. `commit` records branch/sha and diff, reached only through the orchestrator's `commit`
    decision. Its instruction is the automation's to apply: the commit message rides the git
    commit, the version impact is recorded in the event stream and the PR body, and the
    merge-request title and description ride on to `publish`. The first decision creates the
    run's single commit — the tester's and the implementer's files in one commit; every
    failure-loop relay amends it, so the published branch always shows one commit.
11. `rebase` moves that commit onto the latest selected base before either gate.
    If conflicts occur, the stopped rebase is left in place and the raw `ConflictReport` goes
    to `orchestrator`, which delegates resolution to the tester, the implementer, or both in
    sequence and writes each delegate's brief — a `commit` decision is not an option while
    the conflict is unresolved: the skill and the conflict round's prompt say so, and a
    decision that ignores it escalates to the human instead of executing. The human is asked
    through a role-tagged
    `clarify` interrupt (`agent: "orchestrator"`, `return_to: "orchestrator"`) only when the
    delegation is unclear. Each resolution round returns here to continue the rebase
    (no git commands/questions for the delegate); automation stages/continues the rebase.
    Each stopped rebase spends one attempt on the shared `OPENFACTORY_ATTEMPTS` counter. This
    repeats until clean or the attempt bound is reached, at which point the `escalation` node
    offers **Continue** or **Cancel** with origin `conflicts`.
12. `checks` (precommit) and `tests` (prepush) are static-check gates over the rebased commit,
    and `quality`, between them, is the factory's own gate (ADR 0039). It runs on every project:
    Lizard and jscpd judge throwaway copies of the tracked and non-ignored files without network
    access, tests and source apart, so a duplicate counts only within one of them. Its findings spend an attempt and escalate with origin `quality`; analyzers that
    cannot answer escalate uncounted with origin `unavailable`.
    - **Repo-touched (static, no agent).** The gate checks for committed diff against `base_sha`
      (and uncommitted workspace changes). If no files are touched, checks are skipped.
    - **Run the project's checks.** The factory knows common languages and builds the commands from
      the project's own files ([agents.md](agents.md#where-the-checks-come-from)). A failed round
      without progress increments the shared `attempts` counter (since the run began or the human
      last chose Continue). A failing
      report loops back to `orchestrator` alone, which reads it and delegates the next round
      with a fresh brief. The complete output is kept as files that only the orchestrator's view
      contains; the human finds the same files on the run's reports page.
    - When the shared `attempts` counter reaches `OPENFACTORY_ATTEMPTS` (default 5), an
      `escalation` node — a real phase with its own events — raises an interrupt carrying the loop's `origin` —
      `checks`, `quality`, `tests`, `implementation_reviewer`, `conflicts`, `delegates`, `conflict_ignored`,
      `view_violation`, or `protocol_breach` — and that loop's failure feedback,
      offering **Continue** or **Cancel**, optionally beside the human's remark (see
      [section 6](#6-human-in-the-loop-protocol)). Every automatic loop-back counts: a failed gate,
      an implementation reviewer rejection, or a stopped rebase; a clarifying question never does. The relay
      itself is bounded the same way: each completed tester / implementer round increments its
      role's counter, and more calls to either delegate than the bound without a commit
      decision escalates with origin `delegates` — an orchestrator that never commits cannot
      loop the relay forever. The per-role counters reset the moment the orchestrator chooses
      `commit`. A `commit` decision that ignores an unresolved rebase conflict is never
      executed: the first violation escalates at once with origin `conflict_ignored`,
      with nothing counted. A delegate's derived file changes outside its role view (source
      content from the tester, test content from the implementer) are never accepted either:
      the first such violation escalates at once with origin `view_violation`, with nothing
      counted. A structured role whose decision still fails its closed contract after one
      in-session correction escalates at once with origin `protocol_breach`, also uncounted.
      Continue behaves as if the human were not in the loop: every counter resets and the run
      re-enters `orchestrator` with the same report or the implementation reviewer's own sections,
      then the amended commit moves through rebase → checks → quality → tests → implementation_reviewer again. The
      surgical exception is a violation Continue (`conflict_ignored`, `view_violation`, or
      `protocol_breach`) — only the violation flag clears, the counters keep their counts, and
      Continue returns to the role that needs to act (`orchestrator`, or the breaching role). Cancel ends the
      run as `cancelled`, not `failed`.
    - A run cancelled at that decision can later be **resumed for verification only**
      (`POST /api/runs/{id}/resume-verification`, the cockpit's **Resume checks** button): the
      checkpointed thread re-enters at `rebase` *as if `commit` had just finished*, so the run
      re-runs both gates and the agent review against the (possibly fixed) latest base — no
      prompt goes back to any agent, the commit is not amended, and the attempt count is **not**
      reset, so the first failing gate or rejection escalates again immediately. A passing run
      publishes as usual. The action is manual, offered for exactly the runs whose escalation
      decision was answered **Cancel** — the operator's recourse when the checks, not the
      change, were broken (ADR 0024).
    - A fix always re-commits (amends), re-rebases and re-runs both gates, so `tests` failures are
      fixed from the same fresh state as `checks` failures.
13. `implementation_reviewer` — once both gates pass, the read-only **implementation reviewer**
    judges the run's diff against the authoritative prompt — the task or issue that asked for
    it — and everything the human answered in the run, whichever agent asked: an answer
    outranks the prompt (ADR 0040). Its listing
    is the full view, recomputed at review time, so it sees the whole workspace with all
    changes; no brief, gate report, or delegate report crosses into its session. The verdict
    is binary. Approval publishes — the implementation reviewer is a quality gate for the
    human PR review, not a publish alternative — and providers without pull requests end at `done` with the
    approved work as the run's whole deliverable. A rejection carries structured feedback with
    one actionable section per delegate — `tester`, `implementer`, with the explicit `none`
    where a delegate has nothing to address; an all-`none` rejection, or a verdict without its
    shape, is corrected once in the implementation reviewer's own session and then escalates to the human
    instead of looping without content. Every rejection re-enters
    `orchestrator`, which reads the sections and delegates accordingly; the rounds amend the
    single commit, rebase, and re-run both gates before the implementation reviewer judges again, and the
    feedback is spent once the relay completes at `implementer`. A rejection counts as one attempt
    on the same counter as the gates: below the bound `orchestrator` re-delegates at once;
    at the bound the run escalates, and the human's Continue re-enters `orchestrator`.
14. For pull-request providers, `publish` pushes the branch and opens a PR. The backend owns the
    token; the job workspace was cloned from a local mirror and never had credentials. The PR
    title and body are workflow-written from the orchestrator's commit decision — the
    merge-request title, the description, the recorded version impact — never agent-authored
    at the provider: an issue-driven run's body statically carries
    `Closes #<n>`, so merging the PR is what closes the selected issue.
15. When `OPENFACTORY_PR_REVIEW=1`, `pr_review` raises a `pr_review` interrupt. Approving resumes the
    graph and merges; rejecting closes the PR on the provider; leaving it open ends the run
    with the PR still open. The cockpit can re-sync PR state from GitHub at any time, and can
    reject an open PR later from the run's PR card (`POST /pull-request/close`).
16. The `done` node closes every per-agent session the run opened (keys revoked, directories
    deleted). Run becomes `succeeded` (or `failed` with an error event — the runner
    closes the sessions on that path too). Cockpit shows the diff and PR.

A run can be stopped at any time: `POST /api/runs/{id}/cancel` (the cockpit's
Cancel button). A queued or paused run is cancelled
immediately. A running run is *interrupted where it stands* — the runner races
the graph against a cancellation watcher (`OPENFACTORY_CANCEL_POLL_SECONDS`,
default 2s), so even a run stuck inside one long node (an agent in an endless
loop, a hung gate) is stopped, its sandbox containers are force-removed, its
session is closed, and the run lands in `cancelled`. Each node also honors the
request on entry; if the graph reaches a pause instead, the run is cancelled
rather than parked in `needs_input`. The escalation decision offers **Cancel**
for exactly this case. One cancelled run is not quite dead, though: a run the
human cancelled *at escalation* can be resumed for verification only — the
run rebases and re-runs its gates and the agent review without another agent
round, so a checks fix on the base branch can still publish the unchanged
commit (ADR 0024).

### The plan workflow (`workflow: "plan"`)

The same queue, state machine, interrupt machinery, and cancellation semantics — a different
graph and a different agent. The task is a feature idea, not a coding assignment:

1. The planner agent (its own skill, its own models) interviews the human through the same `agent_question`
   interrupts: **one focused question per round**, about anything unclear, conflicting, or
   blocking — anywhere a plan would otherwise rest on an implicit assumption. Answers return
   into the same planner session, so the interview accumulates context.
2. When the planner has nothing material left to ask, it proposes a **plan: a titled
   goal, a brief numbered outline, and one item per step** (validated before use: only a
   whole shaped proposal survives). The skill also sets the balance: few simple items are
   the ideal — merge work that belongs together, split only when an item would be too
   complex for one implementer run.
3. A button-only `plan_confirm` interrupt shows the proposed plan:
   `File the issues` / `Keep refining` (per ADR 0019, nothing destructive; prose is refused
   by the respond API). Refusing asks for revision feedback (free text) and re-enters the
   interview, so the loop closes only when the agent is satisfied *and* the human confirms.
4. On confirmation, the `file` node files the plan through the configured **issue
   tracker** (`OPENFACTORY_ISSUE_TRACKER`; GitHub is built in): one issue per item,
   each labeled with a GitHub-safe label derived from the plan's goal title — truncated
   with a stable hash when needed, so the label identifies the plan's issues as one group
   without exceeding GitHub's 50-character limit — with the plan outline as the issue's
   introduction, the item's contribution as its in-scope section, and every other step
   fenced out as the plan's
   other issues' work. Filing runs strictly after the interrupt, so a resume can never
   file twice. Each issue emits an `issue.created` event; the run's `issue_links`
   carries the links in filing order; the success path emits a `run.issues` summary —
   the plan counterpart of the implementer's `artifact.updated`. A partial tracker
   failure persists the links that did land before failing the run.

The planner never writes code: it reads the repository for context and changes nothing.

Providers without pull requests (a custom directory provider, or the test fixture) skip
`publish`/`pr_review`/`merge`: the implementation reviewer's approval still gates the run, and the approved
work is the run's whole deliverable — the graph ends at `done` straight after `implementation_reviewer`.

## 4. State machine

```
   ┌──── (yield) ─────┐
   ▼                  │
queued ──────────▶ running ──▶ succeeded
   ▲                  │
   │                  ▼
   └── (answer) ── needs_input

queued / running / needs_input ──▶ failed / cancelled
```

- **queued** — waiting for the worker (new run, a resume, or a yielded run).
- **running** — worker is executing the graph.
- **needs_input** — paused on an interrupt.
- **succeeded / failed / cancelled** — terminal.

Only one run may be `running` at a time — the worker is a single-job loop. Any non-terminal run can be
cancelled; a running one carries `cancel_requested` for the few seconds between the request
and the terminal `cancelled` status.

**Queue order** (ADR 0042). The worker claims the queued run with the lowest `scheduling_time`,
oldest first on a tie. `computing_seconds` counts the time a run is executing, and
`scheduling_time` advances with it. A new run, or one returning from the human, starts no lower
than the lowest among the other queued or running runs. The graph stops after every node: if a
queued run has a strictly lower `scheduling_time`, the current one yields (`run.yielded`) and later
continues from its checkpoint (`run.continued`), also after a restart. It does not yield when the
next step only asks the human.

## 5. Data model (SQLite)

```
runs(id, status, task, workflow, repo, issue, issue_links, branch, commit_sha, base_sha, plan,
     summary, error, pr_url, pr_number, pr_state, merged_sha, resume, awaiting_interrupt_id,
     cancel_requested, continue_checkpoint, computing_seconds, scheduling_time,
     created_at, updated_at, started_at, finished_at)
events(id, run_id, seq, type, level, message, data, created_at)
interrupts(id, run_id, kind, title, body, payload, status, response, created_at, answered_at)
```

- `workflow` selects the graph (`implement` default, `plan`); `issue_links` is the JSON array
  of issues a plan run filed, in order. Both decode tolerantly: a garbage or legacy value
  degrades to the coding pipeline / "nothing filed yet", never a crash.
- `base_sha` and `commit_sha` are live metadata, not just preparation records: a gate rebase that
  moves the run onto a newer tip refreshes them (a prepush move that rewrites the run commit
  replaces the stale sha), so every later diff is computed against the latest base and nothing
  recorded about the run points at commits that no longer exist.
- `events` is append-only and drives SSE replay (`Last-Event-ID`).
- LangGraph checkpoints live in a separate SQLite database managed by the checkpointer.
- Persistent agent sessions live on disk, one per (run, agent), under
  `.openfactory/data/agents/<run>/<agent>/`: the state of the conversation, the role's
  view, and its configuration. The graph's state holds none of it.
- JSON payloads are stored as TEXT and (de)serialized at the repository boundary.

### Step folders

Beside the database, `runs/<run>/` has one folder for each step of a run, such as `0007-tester`
([ADR 0048](adr/0048-one-folder-per-step.md)). A step is one visit to a state. Its `step.json` has:

| Field | Meaning |
| --- | --- |
| `phase` | the state |
| `status` | `running`, `waiting` for the human, `done`, `failed` (it did not get through), or `cancelled` |
| `started_at`, `ended_at` | when; waiting counts, too |
| `attempts` | for agents: each try with its `account`, `model`, times, and `outcome`: `ok`, `invalid_result`, `limit`, `signed_out`, `crashed`, or `interrupted` |

## 6. Human-in-the-loop protocol

The format in which steps, agents, and people will pass everything on is in
[messages](messages.md). Runs do not use it yet.

All human input is an interrupt with a `kind`:

| kind | Raised by | Payload | Cockpit affordance |
| --- | --- | --- | --- |
| `clarify` | the orchestrator or the implementation reviewer, via the `clarify` node | question, `agent` (who asked), `return_to` (the asking role's node) | free-text answer, returned to the asking agent's own session |
| `agent_question` | the planner (plan workflow's interview) | question text | free-text answer (consumed by the agent) |
| `escalation` | the implement workflow's `escalation` node | the failing loop's `origin` (`checks`, `tests`, `unavailable`, `implementation_reviewer`, `conflicts`, `delegates`, `conflict_ignored`, `view_violation`, or `protocol_breach`) with its failure feedback | choice buttons + remark |
| `plan_confirm` | the plan workflow's `confirm` node | the proposed plan, rendered as the question | choice buttons + remark |
| `blocked` | any agent whose models are all at their limit, or whose account needs a sign-in | `agent`, `retry_at` (the earliest reset, or null) | continue / cancel buttons + remark, the reset time, a link to AI accounts |
| `pr_review` | the `pr_review` node | PR link/number, summary, branch + choices | approve+merge / reject+close buttons + remark |

Deterministic actions are answered **only** with the interrupt's defined `choices` — rendered as
buttons in the cockpit and enforced by the respond API, which refuses any other answer. The graph
compares choices by equality; an unrecognized value never merges, closes, or cancels anything: a
pull request stays untouched and the run fails, and an escalation continues. A question —
`clarify` or `agent_question` — is answered with free text, which only the asking agent reads.

Every decision takes an optional **remark** beside its choice (ADR 0046). It never changes what the
choice does, is saved on the interrupt, and is shown in the run's log. Where it goes:

| Decision | The remark |
| --- | --- |
| `escalation`, `blocked`: go on | waits for the next orchestrator, planner, or reviewer round, also when the gates run first. The tester and the implementer get it only through the orchestrator's brief. The implementation reviewer reads all of them |
| `plan_confirm`: File the issues | is added to every filed issue, as the section **Remark** |
| `plan_confirm`: Keep refining | is the feedback for the planner, so nothing more is asked |
| `pr_review` | is posted as a comment on the pull request before it is merged or closed. If GitHub refuses the comment, the log says so and the decision still counts |
| Cancel | is kept with the run |

The escalation decision is the one place the implement workflow hands the loop to the human.
Failed gates, implementation reviewer rejections, and stopped rebases all spend one attempt on the same counter;
when it reaches `OPENFACTORY_ATTEMPTS` (default 5), the `escalation` node raises an `escalation`
whose payload names the loop's `origin` — `checks`, `tests`, `implementation_reviewer`, `conflicts`,
`delegates`, `conflict_ignored`, `view_violation`, or `protocol_breach` — and offers **Continue**
or **Cancel** (Cancel is the destructive choice). A clarify never counts.
Checks that Docker cannot run raise the same decision with the origin `unavailable`, at once and
uncounted, with the choices **Try again** and **Cancel** (see [agents.md](agents.md#the-checks-gate)).
The relay carries its own bound on the same threshold: each delegate role counts
its finished rounds since the last commit decision, also those that ended with a question, and more calls to either than the bound
escalate with origin `delegates` — an orchestrator that never commits cannot loop the relay
forever. A `commit` decision that ignores an unresolved rebase conflict is never executed
and never fails the run: the first violation escalates at once with origin
`conflict_ignored`, uncounted, and the human's Continue clears only the violation flag —
the surgical exception to the full counter reset every other origin's Continue takes.
A delegate whose derived changes cross its role view is never accepted either: the first
violation escalates at once with origin `view_violation`, uncounted, with the same surgical
Continue. A role whose decision still fails its closed contract after one in-session
correction escalates with origin `protocol_breach`, also uncounted, and its Continue returns
to that role with the human's remark.
Continue behaves as if the human
were not in the loop: every counter resets and the relay re-runs, then the amended commit moves
through rebase → checks → tests → implementation_reviewer again — the same cycle with the same rules, so
Continue is loop-like rather than a one-off reprieve. Cancel ends the run as `cancelled`. One
cancelled run is not dead: the cockpit offers **Resume checks**, a verification-only resume that
rebases onto the (possibly fixed) latest base and re-runs the gates and the agent review with no
prompt to any agent and the attempt count kept — the operator's recourse when the checks, not
the change, were broken. The first failing gate escalates again immediately (ADR 0024).

Every round is one-shot, so agent questions are mediated by the graph: agents emit a
structured sentinel, the runner parses it, and the dedicated `clarify` node raises the interrupt
(see `docs/agents.md`). On resume, `interrupt()` returns the answer and the graph
continues without re-running side effects that happened before the pause — `clarify` routes the
answer back to the asking role's own session, so the answer joins that agent's conversation and
no other agent ever sees it.

## 7. Security model

The agents are untrusted. Layered controls:

1. **Container isolation** — one container per send and per gate round; the work tree is
   mounted RW; read-only root with a throwaway `/tmp` and `$HOME`; no Docker socket. The repo's git
   metadata lives **outside the mount** (`.openfactory/data/gitdirs/<run>.git`): the agent edits
   files but can never reach `.git` — config, hooks, or refs. The backend addresses the repo with
   explicit `--git-dir`/`--work-tree`, so nothing inside the agent-owned tree can redirect it.
   Each role's persistent session store (`data/agents/<run>/<agent>/session`) is the one additional mount: it
   holds only that agent's own conversation. Every container the backend launches carries
   an `openfactory.managed` label; a startup reconciler removes strays after a crash.
2. **Clean environment** — launched with an explicit allowlist of variables; no user session env,
   no SSH keys, no cloud credentials.
3. **Credentials** — no container receives a GitHub token, and gate containers receive no
   credential at all. **An agent container does hold the login of its AI account**, because the
   provider's own program needs it. OpenFactory never reads that login. The agents' file tools
   cannot open the account's directory or `/proc`, and there is no shell to go around them. A flaw
   in the program itself could still expose the login, so revoke it at the provider if you suspect
   that. Earlier versions kept the credential in the backend; ADR 0035 explains the trade-off.
4. **Network** — the **agent** joins an *internal* Docker network with no internet route. Its only
   other member is the backend, whose host filter tunnels TLS to the AI providers' hosts and
   refuses the rest. The **gate** joins a network with internet access, because dependency
   installs and docker-in-docker need it. No OpenFactory service is reachable from there.
5. **Process hardening** — non-root user, `--cap-drop ALL`, `no-new-privileges`, pids/memory/CPU
   limits, wall-clock timeout. The gate may run programs from its `/tmp` (`go test`
   links its binaries there) and from its home, a directory that lives for one round (package
   managers download runtimes there); the agent's stay noexec. The gate's
   e2e Docker is a per-round privileged `docker:dind` sidecar — never the
   host socket, which the gate must not reach because it executes
   agent-written repo code.
6. **Role-scoped views (the information barrier)** — the manifest's source/test
    classification is a boundary, not a hint. `prepare` freezes one repository listing per
    role from the `apps:` registry: the read-only roles — the orchestrator, the implementation reviewer, and
    the planner on plan runs — see the full tree; the implementer's listing omits every declared
    test path; the tester's carries the declared test paths alone (plus the directories they
    anchor under, scaffolded so it can create new tests). The delegates' listings stay frozen,
    while the orchestrator's and the implementation reviewer's are recomputed from the live workspace on
    every round — they see every change, and their mutating tools are denied outright
    (`edit` on anything), so both read the full up-to-date workspace and never write a byte
    of it. Each role's prompt carries its own
    listing, and the container mounts a directory holding exactly that view, never the
    workspace itself (ADR 0034): a declared test path does not exist for the implementer,
    whatever its tools can do, and neither does the manifest that names it. Symlinks that lead
    out of the workspace are left out. The read-only roles cannot edit files: only `read`,
    `glob`, and `grep` are allowed, and for the orchestrator the tool that changes the manifest's
    test globs without letting an existing file change sides (ADR 0041). After each send the round's changes are merged into
    the workspace. The barrier's backstop runs on real file changes: each delegate round's
    changed files are derived from a before/after snapshot of the workspace (factory
    furniture and git metadata excluded), and the derived set is
    validated against the acting role's view — every path the tester changed must match a
    declared test glob, and no path the implementer changed may — on done rounds and
    question rounds alike, failing the run loudly by name. Gate reports
    never cross the barrier: only the orchestrator reads them, and its contract has it describe
    a failed test to the implementer as behavior. Nothing one agent says is visible to another,
    except a delegate's question, which the orchestrator answers, and the questions to the human, which the implementation reviewer reads with the answers —
    sessions are per (run, agent), a delegate's report-back reaches only the orchestrator, and
    implementation reviewer feedback reaches the relay as one actionable section per role.
7. **Tool rules** — an allow-list: everything is denied, then reading, listing, and searching
   files are allowed, plus editing and the bulk file tool for the implementer and the tester, and the test glob
   tool for the orchestrator.
   There is no shell, no network tool, and no tool that a later version of a program adds. The
   container, the role's view, and the git-dir split are the real boundaries.
8. **Git credential isolation** — the backend keeps a token-bearing mirror. Jobs get a
   credential-free clone (git metadata outside the mount, no `.git` in the workspace). The backend
   commits via the separate git dir, then pushes from the backend and opens the PR. The token is
   passed per git command and never written to config or remotes. The pre-gate rebase rides the
   same boundary: the backend refreshes the mirror, fetches the run's git dir from it, and drives
   the rebase while the agent only ever edits files. Because the workspace is chowned
   to the agent uid, backend git passes `safe.directory` explicitly.

## 8. Git isolation & credentials

```
backend mirror (has PAT)
      │  clone file:///… (no credentials)                     prepare
      ▼
job workspace (sandbox, no remote creds, no .git)
      │  agent edits files, backend commits once, fetches
      │  the mirror, rebases before both gates            (no credentials)
      ▼
backend  git push <github-url>   (PAT passed per command, backend only)
      │  REST API
      ▼
GitHub → PR → review/merge
```

Only the backend ever touches Git metadata and credentials: the agent's whole interface to the
repository is the workspace's files. Every git operation — the token-bearing mirror refresh, the
per-run fetch from that local mirror, the pre-gate rebase and its continuation, the commit, and
the push — runs against the git dir outside the sandbox mount, with the token passed per command
and never written to config or remotes.

Local-directory providers (including the test factory's fixture) skip mirror/push/PR; the
workspace/commit/diff path is the same.

9. **Access to the factory** — OpenFactory has no user accounts. It assumes **one user on a
   machine or private network (VPN) that nobody else can reach**. Compose publishes the cockpit and
   the API on all interfaces, so never expose their ports to the internet. The API refuses requests
   from other websites, which protects against pages open in the same browser, not against people
   on the network.

## 9. How agents run

One container per round runs the provider's program with a constant prompt, the role's view, and
the role's rules. Skills, dossier, result protocol, conversations, and the checks gate:
[`agents.md`](agents.md).

## 10. AI accounts and fallbacks

Accounts, quality levels, model lists, and what happens at a usage limit:
[`ai-accounts.md`](ai-accounts.md).

## 11. Extension points

- **Connectors** — implement `RepoProvider` or `IssueTracker` and register it through a local
  plugin module in `<state>/openfactory_plugins/`. See ADR 0010 and ADR 0020.
- **AI accounts** — add an adapter in `harnesses/`. See
  [`ai-accounts.md`](ai-accounts.md#add-an-account-type).
- **Agents and skills** — factory-owned, not operator-editable. They are constants in
  `agents/skills.py`; a new role joins the same contracts (view, conversation, result protocol).
- **Generated project state** — `openfactory up` initializes and writes everything under
  the state directory: `openfactory.yaml` (`apiVersion: openfactory/v1`, non-secret choices),
  `.env` (secrets, mode `0600`), the rendered `compose.yaml`,
  `openfactory_plugins/`, and runtime `data/` — the skills are factory-owned
  built-ins injected into run workspaces, so there is no skills directory to
  configure.
  In a source checkout the directory is `<repo>/.openfactory/`; for installed
  releases it is `${XDG_DATA_HOME:-~/.local/share}/openfactory`. It is safe to
  delete; `openfactory reset` removes it (optionally keeping `data/`), and
  `openfactory uninstall` removes it with everything else OpenFactory put on
  the machine. `up` creates the full directory tree **as the invoking user
  before Docker sees them**: Docker auto-creates missing bind-mount hosts as
  root, and a root-owned state directory would break every later write. If
  root-owned leftovers exist anyway (from an older install or manual Compose
  runs), `reset` and `uninstall` remove them through the Docker daemon —
  sudo is never required.

## 12. Explicit non-goals

- Jira, AWS, and Grafana repo connectors (the interfaces and plugin registry exist —
  and the issue-tracker seam is deliberately protocol-shaped for Jira/Azure-style trackers;
  see ADR 0020).
- Multi-repo runs, parallel jobs, multi-user/auth.
- A hosted installer; the CLI wraps Docker Compose and installs from the published release.
