# Architecture

This document describes OpenFactory's architecture as shipped — through Milestone 4, the
four-agent implement workflow. It is the source of truth for how the pieces fit together.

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
  **reviewer** relay of the implement workflow, and the **planner** of the plan workflow. Each
  role has its own skill (its complete, factory-owned contract), its own model alias, its own
  view of the workspace, and its own persistent session per run — no agent ever continues
  another agent's conversation.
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
- **Model connector** — the source of models behind the stable aliases (`factory/implementer`,
  `factory/planner`, and the relay's `factory/orchestrator`, `factory/tester`, `factory/reviewer`).
  Exactly
  like a repo connector is the source of code, a model connector decides
  what the alias resolves to (OpenCode Console/Go, an OpenAI-compatible gateway, later
  Anthropic/AWS…). See [`models.md`](models.md).
- **Sandbox** — an ephemeral container with a per-role profile. The *agent*
  sandbox runs headless OpenCode: a minimal image on an internal network.
  The *checks* (gate) sandbox runs repo toolchains: a full image on an
  egress-enabled network, with a per-round docker-in-docker sidecar.
- **Gateway proxy** — the backend's built-in forwarding proxy. All model traffic flows through
  it; it validates per-run gateway tokens, resolves the stable aliases, and holds the only copy
  of the upstream credential.

## 2. Components

```
Cockpit ──REST + SSE──▶ Backend ──SQLite──▶ runs / events / interrupts / LangGraph checkpoints
                          │
                          ├─ Worker (1 job at a time) ──▶ LangGraph graph (per workflow)
                          │                                  │
                          │                                  ├─ AgentRunner, one per role
                          │                                  │   (orchestrator | tester | implementer |
                          │                                  │    reviewer; planner for plan runs;
                          │                                  │   OpenCode; test: Fake*Agent)
                          │                                  ├─ GateRunner (checks container; test: FakeGate)
                          │                                  ├─ RepoProvider (GitHub: clone/PR + issue pull/list; test: fixture)
                          │                                  └─ IssueTracker (plan runs; GitHub; test: fake)
                          │
                          ├─ SandboxDriver ──docker run──▶ agent sandbox (minimal image, internal network,
                          │                                OpenCode, persistent per-(run, agent) session)
                          │                          └──▶ gate sandbox (toolchain image, egress network,
                          │                                bash -lc checks; dind sidecar for e2e)
                          │
                          └─ Gateway proxy (in-process) ──▶ upstream provider(s)
```

### Backend (modular monolith)

One Python process hosts the API and a background worker. State and the queue are behind
interfaces so we can split the worker or swap SQLite for Postgres/Redis later. With one job at a
time, this is simple and adequate.

- `config` — environment-driven settings.
- `db` / `store` — SQLite schema and repositories (runs, events, interrupts).
- `events` — append-only event log + in-process pub/sub for SSE.
- `worker` — claims queued runs, executes/resumes the graph, marks results.
- `automation` — LangGraph state, one graph per workflow (`build_graph` for `implement`,
  `build_plan_graph` for `plan`), and the runner, which dispatches on `run.workflow`.
- `agents` — the production OpenCode AgentRunner, one per role (implementer, orchestrator, tester,
  reviewer, planner), plus the persistent-session runtime (`open` / `send` / `close`, one
  session per (run, agent) with per-agent instance directories and gateway tokens, startup
  reconciliation).
- `layout` — the workspace layout contract: the root `apps:` registry, its validation at
  `prepare`, and the source/test classification every view and report filter is derived from.
- `views` — role-specific workspace projections built from the manifest: the paths each role
  sees, the paths its written changes may touch, and the allow/deny policy the injected bulk
  filesystem tool enforces.
- `reports` — gate reports reduced to the implementer's view: a failing check's name and the
  non-test source paths it flags, fail closed; raw output never reaches the implementer.
- `checks` — the static-checks gate: spec resolution, per-repo discovery, and
  the containerized gate runner. Plan runs skip it entirely.
- `testing` — test-only FakeAgent, FakePlannerAgent, FakeOrchestratorAgent, FakeTesterAgent,
  FakeReviewerAgent, FakeGate, fixture repo
  provider, fake issue tracker, and the explicit test-mode installer.
  Production code never imports it unless `Settings.testing` is on.
- `sandbox` — Docker invocation with security flags; labels every container it
  manages for the startup reconciler.
- `opencode` — config injection, command building, result-protocol parsing.
- `connectors` — repo providers (GitHub plus the shared local-directory base), issue trackers
  (`IssueTracker` protocol + registry, GitHub built in), and model connectors
  (upstream endpoints, presets, and catalog/preflight calls), plus the local plugin registry.
- `tokens` — per-run gateway tokens: minting, scoping, expiry, and revocation,
  backed by the `gateway_tokens` table (SHA-256 hashes only).
- `proxy` — the model-gateway proxy: sandbox tokens in, provider keys out.
  Validates the bearer token, rewrites the `implementer`/`planner`/`orchestrator`/`tester`/
  `reviewer`/`switch/*` aliases to concrete models, attaches the upstream
  credential and session header, and streams the response back.
- `paths` / `manifest` — canonical state layout and the manifest schema. The
  lifecycle CLI is a separate Go module in `src/cli/`; connector scaffolding ships
  as a documented template instead of generated code.
- `system` — release version reporting and cockpit-driven stack upgrades.
- `setup` / `runtimes` — cockpit-driven activation: readiness, runtime and repository
  connections, and the model connector preset (persisted in the database, `.env`, and the
  manifest; the proxy resolves the preset from the live settings, so changes
  apply without a restart).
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

Single-page app. TanStack Query owns server state; SSE pushes live events. React Flow renders the
LangGraph phases. Interrupts render as typed cards. A small unified-diff viewer shows changes.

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
3. Worker claims it (atomically `queued → running`) and emits `run.status` + `phase.started`.
4. LangGraph runs the implement graph
   `prepare → orchestrator → tester → orchestrator → implementer → commit → rebase → checks → tests → reviewer → publish → pr_review → merge → done`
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
5. `orchestrator` — the read-only **orchestrator** is the single entry point for every round:
   it reads the task or issue, failed gate reports, reviewer feedback, and rebase-conflict
   reports, and returns a validated `DelegateDecision` (`role`: `tester` or `implementer`, and
   a non-empty `brief`). An unshaped decision, a blank brief, or an implementer brief naming
   a declared test path fails the run loudly. The orchestrator routes and relays only — it
   never authors architecture, acceptance criteria, code, or tests. A fresh change delegates
   to the tester first, then to the implementer on TDD order, one delegate per round. Raw
   reports reach only the orchestrator, the human's decision, and the event stream.
6. `tester` — the **tester** writes, from the orchestrator's brief alone and before any
   implementation exists, the tests that would falsify a buggy implementation of it: it
   creates, updates, and deletes test files at the paths the manifest declares as tests. Its
   repository listing carries only those paths, so no source crosses into its session; a
   `changed_files` entry outside the declared globs fails the run, naming the path. The tests
   it writes ride the run's single commit like any other workspace change, and its round
   returns to `orchestrator`, which relays the implementer's brief.
7. `implementer` — the **implementer** codes from its own relayed brief, behind the information
   barrier: every declared test path is outside its view — excluded from its listing, denied
   to its tools, and never named by a gate report (see the security model). Its prompt carries
   only the brief; the orchestrator's and tester's conversations never cross roles with it.
8. Any relay agent — orchestrator, tester, implementer, or reviewer — may ask **at most one
   question per round**. The `clarify` node calls LangGraph `interrupt()` with `kind: clarify`, the
   question, `agent` (who asked), and `return_to` (the asking role's node); the run becomes
   `needs_input` and the interrupt is stored/emitted. The worker stops.
9. Cockpit shows the card; user answers → `POST /api/runs/{id}/interrupts/{iid}/respond`.
   Backend marks the interrupt answered, re-queues the run for resume. The worker calls the graph
   with `Command(resume=answer)`; `clarify` routes the answer back to the asking role's own
   session — the same send, the same conversation — and the answer appears only in that agent's
   next prompt. A clarify never escalates and never counts as an attempt.
10. `commit` records branch/sha and diff. The first round creates the run's single
    commit — the tester's and the implementer's files in one commit; every failure-loop relay
    amends it, so the published branch always shows one commit.
11. `rebase` moves that commit onto the latest selected base before either gate.
    If conflicts occur, the stopped rebase is left in place and the raw `ConflictReport` goes
    to `orchestrator`, which delegates resolution to the tester, the implementer, or both in
    sequence and writes each delegate's brief. The human is asked through a role-tagged
    `clarify` interrupt (`agent: "orchestrator"`, `return_to: "orchestrator"`) only when the
    delegation is unclear. Each resolution round returns here to continue the rebase
    (no git commands/questions for the delegate); automation stages/continues the rebase.
    Each stopped rebase spends one attempt on the shared `OPENFACTORY_ATTEMPTS` counter. This
    repeats until clean or the attempt bound is reached, at which point the `escalation` node
    offers **Continue** or **Cancel** with origin `conflicts`.
12. `checks` (precommit) and `tests` (prepush) are static-check gates over the rebased commit.
    - **Repo-touched (static, no agent).** The gate checks for committed diff against `base_sha`
      (and uncommitted workspace changes). If no files are touched, checks are skipped.
    - **Run configured checks.** Static checks are defined per repository (manual or discovered by
      static strategies such as `npm run test/lint/typecheck`, `pytest`, `ruff`, `make lint/test`).
      The repo's saved checks for the stage run in the gate container. Failures increment the
      shared `attempts` counter (since the run began or the human last chose Continue). A failing
      report loops back to `orchestrator` alone, which reads it and delegates the next round
      with a fresh brief. Raw output, test paths, and test names never reach a delegate; the
      sanitized report (the failing checks and at most the non-test source paths and lines they
      flag, failing closed) is what the human's decision sees, and the unsanitized report stays
      with the human and the event stream.
    - When the shared `attempts` counter reaches `OPENFACTORY_ATTEMPTS` (default 3), an
      `escalation` node — a real phase with its own events — raises an interrupt carrying the loop's `origin` —
      `checks`, `tests`, `reviewer`, or `conflicts` — and that loop's failure feedback,
      offering **Continue** or **Cancel**. Every automatic loop-back counts: a failed gate,
      a reviewer rejection, or a stopped rebase; a clarifying question never does.
      Continue behaves as if the human were not in the loop: the count resets and the run
      re-enters `orchestrator` with the already-sanitized report or the reviewer's own sections,
      then the amended commit moves through rebase → checks → tests → reviewer again.
      Cancel ends the run as `cancelled`, not `failed`.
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
13. `reviewer` — once both gates pass, the read-only **reviewer** judges the run's diff
    against the authoritative prompt alone — the task or issue that asked for it. The verdict
    is binary. Approval publishes — the reviewer is a quality gate for the human PR review,
    not a publish alternative — and providers without pull requests end at `done` with the
    approved work as the run's whole deliverable. A rejection carries structured feedback with
    one actionable section per delegate — `tester`, `implementer`, with the explicit `none`
    where a delegate has nothing to address; an all-`none` rejection, or a verdict without its
    shape, fails the run loudly instead of looping without content. Every rejection re-enters
    `orchestrator`, which reads the sections and delegates accordingly; the rounds amend the
    single commit, rebase, and re-run both gates before the reviewer judges again, and the
    feedback is spent once the relay completes at `implementer`. A rejection counts as one attempt
    on the same counter as the gates: below the bound `orchestrator` re-delegates at once;
    at the bound the run escalates, and the human's Continue re-enters `orchestrator`.
14. For pull-request providers, `publish` pushes the branch and opens a PR. The backend owns the
    token; the job workspace was cloned from a local mirror and never had credentials. The PR
    body is workflow-written, never agent-authored: an issue-driven run's body statically carries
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

1. The planner agent (its own skill, its own `factory/planner` alias behind a
   cheap-but-effective model) interviews the human through the same `agent_question`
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
`publish`/`pr_review`/`merge`: the reviewer's approval still gates the run, and the approved
work is the run's whole deliverable — the graph ends at `done` straight after `reviewer`.

## 4. State machine

```
queued ──▶ running ──▶ succeeded
   ▲          │  ▲
   │          ▼  │ resume
   │     needs_input
   │          │
   └──────────┘ (answer)
              │
              ▼
           failed / cancelled
```

- **queued** — waiting for the worker (new run or a resume).
- **running** — worker is executing the graph.
- **needs_input** — paused on an interrupt.
- **succeeded / failed / cancelled** — terminal.

Only one run may be `running` at a time — the worker is a single-job loop. Any non-terminal run can be
cancelled; a running one carries `cancel_requested` for the few seconds between the request
and the terminal `cancelled` status.

## 5. Data model (SQLite)

```
runs(id, status, task, workflow, repo, issue, issue_links, branch, commit_sha, base_sha, plan,
     summary, error, pr_url, pr_number, pr_state, merged_sha, resume, awaiting_interrupt_id,
     cancel_requested, created_at, updated_at, started_at, finished_at)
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
  `.openfactory/data/agents/<run>/<agent>/`: `session/` (the OpenCode session store, mounted
  per send) and `meta.json` (backend-private: session id, the agent, per-instance key). Small
  role-keyed handles `{instance_id, session_id, agent}` ride in the LangGraph state.
- JSON payloads are stored as TEXT and (de)serialized at the repository boundary.

## 6. Human-in-the-loop protocol

All human input is an interrupt with a `kind`:

| kind | Raised by | Payload | Cockpit affordance |
| --- | --- | --- | --- |
| `clarify` | any relay agent — orchestrator, tester, implementer, or reviewer — via the `clarify` node | question, `agent` (who asked), `return_to` (the asking role's node) | free-text answer, returned to the asking agent's own session |
| `agent_question` | the planner (plan workflow's interview) | question text | free-text answer (consumed by the agent) |
| `escalation` | the implement workflow's `escalation` node | the failing loop's `origin` (`checks`, `tests`, `reviewer`, or `conflicts`) with its failure feedback | choice buttons only |
| `plan_confirm` | the plan workflow's `confirm` node | the proposed plan, rendered as the question | choice buttons only |
| `pr_review` | the `pr_review` node | PR link/number, summary, branch + choices | approve+merge / reject+close / leave open buttons |

Deterministic actions are answered **only** with the interrupt's defined `choices` — rendered as
buttons in the cockpit and enforced by the respond API, which refuses any other answer. The graph
compares choices by equality; an unrecognized value takes the non-destructive branch (leave the
PR open, continue at escalation) rather than parsing prose into a merge, close, or cancel. Free text is
reserved for the question kinds — `clarify` and `agent_question` — where the answer is consumed by
the asking agent and never matched into an action.

The escalation decision is the one place the implement workflow hands the loop to the human.
Failed gates, reviewer rejections, and stopped rebases all spend one attempt on the same counter;
when it reaches `OPENFACTORY_ATTEMPTS` (default 3), the `escalation` node raises an `escalation`
whose payload names the loop's `origin` — `checks`, `tests`, `reviewer`, or `conflicts` — and
offers **Continue** or **Cancel** (Cancel is the destructive choice). A clarify never counts.
Continue behaves as if the human
were not in the loop: the count resets and the relay re-runs, then the amended commit moves
through rebase → checks → tests → reviewer again — the same cycle with the same rules, so
Continue is loop-like rather than a one-off reprieve. Cancel ends the run as `cancelled`. One
cancelled run is not dead: the cockpit offers **Resume checks**, a verification-only resume that
rebases onto the (possibly fixed) latest base and re-runs the gates and the agent review with no
prompt to any agent and the attempt count kept — the operator's recourse when the checks, not
the change, were broken. The first failing gate escalates again immediately (ADR 0024).

OpenCode headless is one-shot, so agent questions are mediated by the graph: agents emit a
structured sentinel, the runner parses it, and the dedicated `clarify` node raises the interrupt
(see `docs/opencode-integration.md`). On resume, `interrupt()` returns the answer and the graph
continues without re-running side effects that happened before the pause — `clarify` routes the
answer back to the asking role's own session, so the answer joins that agent's conversation and
no other agent ever sees it.

## 7. Security model

The agents are untrusted. Layered controls:

1. **Container isolation** — one container per send and per gate round; the work tree is
   mounted RW; read-only root with tmpfs for `/tmp` and `$HOME`; no Docker socket. The repo's git
   metadata lives **outside the mount** (`.openfactory/data/gitdirs/<run>.git`): the agent edits
   files but can never reach `.git` — config, hooks, or refs. The backend addresses the repo with
   explicit `--git-dir`/`--work-tree`, so nothing inside the agent-owned tree can redirect it.
   Each role's persistent session store (`data/agents/<run>/<agent>/session`) is the one additional mount: it
   holds only that agent's own OpenCode session, and the backend-private `meta.json` beside it (with
   the per-instance gateway key) is never mounted. Every container the backend launches carries
   an `openfactory.managed` label; a startup reconciler removes strays after a crash.
2. **Clean environment** — launched with an explicit allowlist of variables; no user session env,
   no SSH keys, no cloud credentials.
3. **Scoped credentials** — only a per-run gateway token is injected,
   minted when the run's session opens and revoked when it closes. The token
   is only useful against the backend's own proxy, which swaps in the real
   upstream credential server-side; the provider key never enters the
   sandbox. A token that expires while the run is paused on an interrupt is
   re-minted on the next send. GitHub tokens never enter the sandbox (or the
   gate).
4. **Network egress** — the split sandboxes have opposite needs, so they get
   opposite networks. The **agent** joins an *internal* Docker network with no
   internet route; its only other member is the backend's gateway proxy,
   which is the only place a provider credential exists. The **gate** joins an
   egress-enabled network: dependency installs and docker-in-docker image
   pulls need it, and no OpenFactory service — so no model token — is
   reachable from there.
5. **Process hardening** — non-root user, `--cap-drop ALL`, `no-new-privileges`, pids/memory/CPU
   limits, wall-clock timeout. The gate's `/tmp` tmpfs allows exec (`go test`
   executes the binaries it links there; the agent's stays noexec), and its
   e2e Docker is a per-round privileged `docker:dind` sidecar — never the
   host socket, which the gate must not reach because it executes
   agent-written repo code.
6. **Role-scoped views (the information barrier)** — the manifest's source/test
    classification is a boundary, not a hint. `prepare` freezes one repository listing per
    role from the `apps:` registry: the read-only roles — the orchestrator, the reviewer, and
    the planner on plan runs — see the full tree; the implementer's listing omits every declared
    test path; the tester's carries the declared test paths alone (plus the directories they
    anchor under, scaffolded so it can create new tests). Each role's prompt carries its own
    listing, and the same declared globs become that role's OpenCode permission
    `read`/`edit` denies — the implementer cannot even read a declared test path, and the
    narrow views cannot read the manifest that names their bounds. The tester's reported
    `changed_files` are validated against its declared globs: a path outside them fails the run
    by name. Gate reports cross the barrier only through the sanitizer (`reports`): a failing
    check reaches the implementer as the check's name and the non-test source paths and lines
    it flags, and the filter fails closed. Nothing one agent says is visible to another —
    sessions are per (run, agent), and reviewer feedback reaches the relay as one
    actionable section per role.
7. **OpenCode permissions** — explicit deny for `shell` (the agent never runs
   commands; the gate owns checks, the backend owns git), plus
   `external_directory`, `.git/**`, factory-managed config, pushes, and
   network tools. `--auto` resolves any remaining `ask` to allow, while
   configured `deny` rules still win. The container and the git-dir split are
   the real boundaries; permissions are defense in depth — and the agent image
   contains no shell to run anything with even if one leaked through. The
   factory-injected `workspace_bulk_fs` tool adds workspace-relative,
   role-scoped bulk file operations under the same boundary: it rejects escapes
   and protected paths, validates atomically, and never invokes a command.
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

## 9. OpenCode integration

Per job the backend writes a factory-managed bundle into the workspace:

```
opencode.json                 providers → the backend's gateway, permissions, model/agent defaults
.opencode/agents/*.md         factory agent definitions — one file per role, all five shipped
.opencode/skills/openfactory/SKILL.md   the selected role's built-in skill
.opencode/plugins/ + scope    the workspace-scoped bulk filesystem tool (implementer/tester only)
AGENTS.md                     repository instructions, routing to the run's skill
```

Every piece is factory-owned and immutable to the operator: the skills are
factory constants with no operator-editable file behind them — the bundle
writer injects them, `up` renders nothing, and the cockpit's agent settings
page displays each skill read-only (`GET /api/agents`). The skills tell each
agent it operates inside a factory: the implementer learns the factory runs
the static checks for it (results arrive as a sanitized report reduced to its
view) and never to run them itself; the tester learns it writes only the
paths the manifest declares as tests; the orchestrator and reviewer learn they
read and judge but never write; the planner learns the interview protocol and
the issue-quality rules, and never to modify, commit, or push.

Then runs (one workspace serves one run of one workflow, so the flags select
the role and its model alias):

```bash
opencode run --standalone --archived --auto --format json \
  --agent factory-implementer --model factory/implementer "<prompt>"
opencode run … --agent factory-orchestrator --model factory/orchestrator "<routing prompt>"
opencode run … --agent factory-tester    --model factory/tester    "<test prompt>"
opencode run … --agent factory-reviewer  --model factory/reviewer  "<review prompt>"
opencode run … --agent factory-planner   --model factory/planner   "<interview prompt>"
```

The run keeps **one persistent OpenCode session per role** on disk (see
[`opencode-integration.md`](opencode-integration.md#persistent-sessions));
each send starts a fresh container that continues that role's session via
`--session <id>`. Details, exact config, and the result protocol:
[`opencode-integration.md`](opencode-integration.md).

### Static checks gate

After `commit`, one `rebase` moves the workspace onto the latest selected base:
the provider refreshes its backend-owned mirror, the run's git dir fetches from
it, and the single run commit is replayed. Then both gates — `checks` (**precommit**)
and `tests` (**prepush**) — run against that same clean, rebased commit in a
short-lived gate container (the toolchain image, workspace mounted, no
model access, egress-enabled). E2e suites get a real Docker: every gate round
starts a throwaway privileged docker-in-docker sidecar on the gate network, and
the round's containers talk to it via `DOCKER_HOST` — the host daemon is never
exposed to the gate, because the gate executes agent-written repo code. A rebase
conflict is reported to `orchestrator` alone, which writes a brief and delegates
resolution to the tester, the implementer, or both; the delegates edit files,
and the backend validates the resolutions, stages them, and continues the rebase
(ADR 0029). A failing gate report or reviewer rejection likewise goes to
`orchestrator` alone; only its relayed brief crosses into a delegate's session,
while the unsanitized report stays with the human and the event stream. Failed
gates, reviewer rejections, and stopped rebases all spend one attempt on the
shared `OPENFACTORY_ATTEMPTS` counter; clarifying questions never do. After
`OPENFACTORY_ATTEMPTS` attempts (default 3), an `escalation` node raises a
`escalation` interrupt carrying the failing loop's `origin` (`checks`,
`tests`, `reviewer`, or `conflicts`) and letting the human continue or cancel
the run. Cancelling there is
not final: the run can be resumed for verification only — re-entering the
checkpoint at `rebase` with the attempt count kept, so the gates and the agent
review re-run without another fix round and escalate again on the first
failure (ADR 0024).
Checks come from settings,
the manifest, or opt-in per-repo discovery (ruff, make targets, npm scripts,
pytest); nothing configured means nothing runs — no move and no checks.
Commands execute with `bash -lc`. The gate image ships the toolchain (`uv`,
`pnpm`, `ruff`, `pytest`, Go, make, git, the Docker CLI and compose plugin) —
setup and each check run in separate containers sharing only the staged copy,
so tools cannot be installed from inside the gate. A repo can save an
idempotent `setup_command` that the gate runs before each check's container
(e.g. to install dependencies); only the dependencies land in the copy.
Setup output must be git-ignored: `commit` stages untracked files.

## 10. Model-gateway proxy

- The backend itself is the model gateway: a FastAPI route group under
  `/gateway/v1` that the sandbox's OpenCode provider points at. There is no
  gateway sidecar and no gateway key database — one fewer container, and one
  fewer proxy hop in front of the provider's own gateway.
- Aliases are resolved server-side: the request's `implementer` / `planner` /
  `orchestrator` / `tester` / `reviewer` maps to
  the concrete model of the **selected model connector** (persisted in the
  database, `.env`, and the manifest by cockpit setup; the proxy reads the
  live settings, so a switch applies without any restart).
- Every connector also honors a `switch/*` namespace: any concrete model id
  the connector offers can ride `switch/<model>`. This powers **runtime model
  switching** — the operator picks any agent's model in the cockpit, the choice
  is persisted in the database (`agent_settings` table), and from the next run
  that agent's OpenCode alias (`factory/implementer`, `factory/planner`,
  `factory/orchestrator`, `factory/tester`, or `factory/reviewer`) binds to
  `switch/<model>`.
- Agents and OpenCode reference the stable aliases (`factory/implementer`,
  `factory/planner`, and the relay's `factory/orchestrator`, `factory/tester`,
  `factory/reviewer`); swapping the connector or upstream model does not touch
  prompts or agent config. The planner and orchestrator ride cheap-but-effective
  defaults (haiku/mini class) — interviews, issue drafting, and routing/relaying
  do not need the implementer's model.
- The sandbox authenticates with a **per-run gateway token** (`tokens.py`,
  `gateway_tokens` table, SHA-256 hashes only). Tokens are scoped to every
  agent alias (`implementer`, `planner`, `orchestrator`, `tester`, `reviewer`) **and** the
  `switch/*` namespace (so the operator's choice
  stays reachable); the backend issues and revokes them. If per-run tokens
  are disabled, a single shared non-expiring token is used — the provider
  credential still never enters the sandbox.
- Error mapping stays with the factory: the proxy passes provider responses
  through unchanged (status and body), and the backend's send loop reacts to
  rate limits and auth failures from the agent's output.

## 11. Extension points

- **Connectors** — implement `RepoProvider`, `IssueTracker`, or `ModelConnector` and register
  through a local plugin module dropped into `<state>/openfactory_plugins/` (issue trackers
  register through the same plugin mechanism and `OPENFACTORY_ISSUE_TRACKER`). See ADR 0010
  and ADR 0020.
- **Agents and skills** — factory-owned, not operator-editable: the bundle
  writer injects the five role definitions and their skills on every run,
  and the cockpit displays each skill read-only. Extending the roster means
  changing the factory itself — the definitions and skill texts are constants
  in the factory's source (`opencode/bundle.py`), and a new role joins the same
  relay contracts (view, session, result protocol) rather than dropping a file
  into the workspace.
- **Tools** — OpenCode built-ins, MCP servers, or plugins (`mcp` / `plugins` config).
  Factory agent bundles add one workspace-scoped bulk filesystem plugin tool
  (`workspace_bulk_fs`) for the implementer and tester: it performs batch
  move/copy/delete/rename with glob/regex selectors, validates the whole batch
  before mutating, rolls back on failure, and enforces a generated per-role path
  policy plus protected-path denies. It uses the checked-out workspace as its
  root (never a hardcoded path), needs no shell or extra runtime in the
  distroless agent image, and is not exposed to read-only roles or to the
  operator's own OpenCode session.
- **Models** — add a model connector that describes an upstream endpoint and
  its default models; agents keep the stable aliases.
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

- Jira, AWS, and Grafana repo/model connectors (the interfaces and plugin registry exist —
  and the issue-tracker seam is deliberately protocol-shaped for Jira/Azure-style trackers;
  see ADR 0020).
- Multi-repo runs, parallel jobs, multi-user/auth.
- A hosted installer; the CLI wraps Docker Compose and currently builds from the checkout.
- Hosted/versioned image distribution (up works from a checkout; publishing images is next).
