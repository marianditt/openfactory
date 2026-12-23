# Roadmap

Milestones are vertical slices. Each one ends in something demonstrable, not just scaffolding.

## Milestone 0 — Local walking skeleton *(done)*

**Goal:** prove the whole path Cockpit → Backend → LangGraph → agent → diff, locally.

Scope:
- Monorepo scaffold, Compose (LiteLLM + backend + cockpit), sandbox image.
- SQLite state/event/queue schema; single-worker execution; SSE stream with replay.
- LangGraph graph: `prepare → code (clarify interrupt) → commit → done`, SQLite
  checkpointer, resume via `Command(resume=…)`.
- Deterministic test agent (no key/Docker, test factory only) **and** a real OpenCode runner
  wired to the sandbox.
- OpenCode config/agent/skill injection + structured result protocol.
- Cockpit: composer, run board, React Flow phase graph, live logs, interrupt card, diff viewer.
- Fixture repository used only by tests and explicit test mode.
- Docs: architecture, API, OpenCode integration, roadmap, ADRs.

Acceptance criteria:
- [x] `OPENFACTORY_TESTING=1 make dev-backend` + `make dev-cockpit` runs with no LLM key or Docker.
- [x] Submitting a task creates a run that visibly walks the phases.
- [x] The test agent asks one question; answering it resumes and completes the run.
- [x] The completed run shows the agent's change as a diff.
- [x] Backend tests pass; cockpit typechecks/builds.
- [x] Real OpenCode path is the production default and documented.

Out of scope: GitHub, PRs, push, cockpit setup, multi-repo, auth, parallelism.

## Milestone 1 — GitHub, review/merge, cockpit setup *(implemented; release verification pending)*

**Goal:** real issue → PR → review/merge, plus the setup experience.

- `RepoProvider` interface finalized; GitHub implementation (PAT).
- Backend mirror + credential-free job clone + backend fetch/push (no token in sandbox).
- Push branch, open PR, `pr_review` interrupt, cockpit review + merge or reject.
- Sandbox hardening pass: internal network verified, egress allowlist tested, resource limits,
  permission regression tests.
- LiteLLM per-job virtual keys + retry/fallback policy + error surfacing.
- Generated state directory: manifest, `.env`, Compose stack, gateway config, plugins, data.

Acceptance criteria:
- [x] From a clean machine, `openfactory up` yields a running stack that activates from the
  cockpit (connect a repository and an agent runtime).
  *Verified: `curl | sh` installs the CLI (Linux, Docker only), `up` pulls pinned release images
  from ghcr.io — never builds — and the state lives under the XDG data home (the checkout's
  `.openfactory/` in dev).*
- [x] A GitHub issue produces a PR; the sandbox never sees the PAT (mirror + credential-free clone;
  covered by provider/graph tests against a local remote and a mocked API).
- [x] Cockpit can approve and merge, reject and close, or leave a PR open; status round-trips
  from GitHub (`pr_review` interrupt + Sync).

Also delivered: `.openfactory/` state generation (manifest, `.env`, stack, gateway, plugins, data),
connector registry, hardened Docker sandbox (virtual keys, network boundary, resource limits), and
ADRs 0009–0013.

## Milestone 2 — Extensibility & operations

- Connector packages for Jira/AWS/Grafana (manifest-driven, entry points).
- Agent/skill bundles; the reviewer agent (both delivered with Milestone 4's relay).
- Metrics (duration, tokens, cost), richer status visualizations, run history.
- Migrations, backup/restore, `doctor` diagnostics.
- Optional worker split (separate process) and Postgres/Redis backends behind interfaces.
- Multi-repo runs and, later, concurrency.

Delivered early (see ADR 0014): persistent agent sessions per run and the static-checks gate
with a fix loop and human escalation (`checks`/`tests` phases).

## Milestone 3 — Planning as a first-class workflow *(implemented; release verification pending)*

**Goal:** an idea goes in, a labeled plan of small issues comes out — drafted by an agent,
confirmed by a human, filed on the work tracker, one issue per planned step.

- A second workflow on the same runner: `RunCreate(workflow="plan")` executes the plan
  graph (`prepare → interview → clarify → confirm → file → done`) while `implement` runs
  the coding pipeline unchanged.
- The planner agent: its own skill, its own `factory/planner` alias behind a
  cheap-but-effective default model, the same per-agent model override, interview prompts,
  and a result protocol that carries the structured plan.
- The interview loop closes only from both sides: agent questions one at a time until
  nothing material is missing; the human confirms the plan button-only or sends it
  back with revision feedback (ADR 0019 rules apply — nothing destructive).
- The issue-tracker connector: `IssueTracker` protocol + registry,
  `OPENFACTORY_ISSUE_TRACKER` config, GitHub built in, Jira/Azure-style connectors
  addable without graph changes (ADR 0020).
- The cockpit: a workflow picker, workflow-specific phase graphs, filed-issue cards
  grouped by the plan's label, `run.issues`/`issue.created` events.

Acceptance criteria:
- [x] A plan run interviews (question interrupt), proposes, and files exactly after
  confirmation; refusing re-enters the interview with the human's feedback (graph tests
  against the fake tracker).
- [x] The run's `issue_links` are persisted (and survive partial tracker failures),
  surfaced in the cockpit with links back to the tracker.
- [x] The implement workflow is unchanged by the second graph (regression test).
- [ ] A real GitHub repository filing round-trip, verified from a clean machine.

## Milestone 4 — The agent team and the manifest-driven layout *(implemented)*

**Goal:** one task becomes one reviewed change through a relay of specialized agents — a
read-only orchestrator routes and relays briefs, the tester writes falsifying tests before
any code exists, the implementer codes, the reviewer gates publication — over a workspace
whose manifest declares, per app, where source lives and where tests live, so every role
gets its own view.

- The implement graph grew the relay nodes:
  `prepare → orchestrator → tester → orchestrator → implementer → commit → rebase → checks → tests → reviewer → publish → pr_review → merge → done`.
  `orchestrator` is the single entry point for the task or issue, failed gates, reviewer
  rejections, and rebase-conflict reports; the read-only **orchestrator** returns a
  validated `DelegateDecision` (`role`: `tester` or `implementer`, plus a non-empty
  `brief`) and relays a focused brief to that delegate alone (ADR 0029, superseding
  ADR 0026's drafted implementation plan). `tester` writes, from the orchestrator's brief
  alone and before any implementation exists, the tests that would falsify a buggy
  implementation of it. `reviewer` gates publication with a binary verdict against
  the authoritative task or issue, and a rejection carries one actionable section per
  delegate (`tester`, `implementer`, the explicit `none` where a delegate has nothing to
  address); every rejection re-enters `orchestrator`, which decides the next round. A
  stopped rebase sends the raw conflict report to `orchestrator`, which delegates
  resolution to the tester, the implementer, or both and asks a human only when the
  delegation is unclear.
- The root `openfactory.yaml` **`apps:` registry**: one entry per app, naming the
  directory that owns its source and the repo-relative globs that name its tests.
  `prepare` validates it before any agent sees the workspace, and the one
  source/test classification drives every role view, every report filter, and the
  bulk tool's scope (ADR 0027). This repository's own manifest declares the backend,
  the CLI, and the cockpit.
- Per-agent views and sessions: the read-only roles see the full tree; the implementer's
  view omits every declared test path; the tester's carries the declared test paths
  alone. Each role keeps its own persistent session per (run, agent), and a role-tagged
  `clarify` interrupt routes every answer back to the asking agent's own session
  (ADR 0028).
- The factory-injected **`workspace_bulk_fs`** tool for the two writing roles:
  workspace-relative bulk move/copy/delete/rename with glob/regex selectors, a
  per-role path policy plus protected-path denies, whole-batch validation that fails
  atomically — and no shell or extra runtime in the distroless agent image.
- Skills became **factory-owned immutable constants**, shown read-only in the cockpit's
  agent settings (superseding ADR 0015's operator-editable skills); the roster grew
  per-agent model aliases (`factory/orchestrator`, `factory/tester`, `factory/reviewer`)
  with the same per-agent model picker and preflight.
- The escalation interrupt carries its failing loop's **`origin`** (`checks`, `tests`,
  `reviewer`, or `conflicts`); Continue behaves loop-like (count reset, relay re-runs,
  gates and review re-run), and a run cancelled there can resume **verification only** —
  rebase, gates, and agent review with no prompt to any agent, escalating again on the
  first failure (ADR 0024).

Acceptance criteria:
- [x] The orchestrator's delegate decisions and briefs reach the tester's and the
  implementer's prompts; an unshaped decision, a blank brief, or an implementer brief
  naming a declared test path fails the run loudly.
- [x] The tester writes tests before any implementation exists, only at the declared
  paths, and its changes ride the run's single commit; an out-of-glob `changed_files`
  entry fails the run by name.
- [x] The implementer never sees a test path — not in its listing, not through its
  tools, not in a gate report; the tester never sees a source path.
- [x] A reviewer rejection re-enters the orchestrator, which delegates the next round;
  the feedback is spent once the relay completes and the rejection counts as one
  attempt on the shared `OPENFACTORY_ATTEMPTS` counter.
- [x] A missing or misdeclared `apps:` entry fails `prepare` with the app path and the
  offending glob.
- [x] Continue at escalation re-runs the same cycle with the count reset; a cancelled
  run resumes for verification only and escalates again immediately on the first
  failure.

Also delivered: ADRs 0026–0029 (0029 supersedes 0026), the four fake relay agents for
the test factory, and the cockpit's relay-aware phase graph (orchestrator/tester/reviewer
nodes, per-asker clarify routing, escalation origins, read-only skill display).

## Non-goals (for now)

- A hosted multi-tenant SaaS.
- Replacing GitHub/Jira UIs.
- Letting agents talk directly to users outside the cockpit.
