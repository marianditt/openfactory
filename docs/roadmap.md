# Roadmap

Milestones are vertical slices. Each one ends in something demonstrable, not just scaffolding.

## Milestone 0 — Local walking skeleton *(done)*

**Goal:** prove the whole path Cockpit → Backend → LangGraph → agent → diff, locally.

Scope:
- Monorepo scaffold, Compose (LiteLLM + backend + cockpit), sandbox image.
- SQLite state/event/queue schema; single-worker execution; SSE stream with replay.
- LangGraph graph: `intake → code (clarify interrupt) → commit → done`, SQLite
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
- `openfactory` CLI (Typer + Rich): `up/down/status/doctor/reset`,
  `add connector` (scaffolds boilerplate + extension point), `migrate`. It only runs the stack;
  activation and configuration happen in the cockpit. Wraps Docker Compose.
- Generated `.openfactory/` state: manifest, `.env`, Compose stack, gateway config, plugins, data.

Acceptance criteria:
- [ ] From a clean machine, `openfactory up` yields a running stack that activates from the
  cockpit (connect a repository and an agent runtime).
  *Verified from a checkout; publishing versioned images is the remaining distribution step.*
- [x] A GitHub issue produces a PR; the sandbox never sees the PAT (mirror + credential-free clone;
  covered by provider/graph tests against a local remote and a mocked API).
- [x] Cockpit can approve and merge, reject and close, or leave a PR open; status round-trips
  from GitHub (`pr_review` interrupt + Sync).
- [x] `openfactory add connector` produces a documented scaffold that is imported at startup.

Also delivered: `.openfactory/` state generation (manifest, `.env`, stack, gateway, plugins, data),
connector registry, hardened Docker sandbox (virtual keys, network boundary, resource limits), and
ADRs 0009–0013.

## Milestone 2 — Extensibility & operations

- Connector packages for Jira/AWS/Grafana (manifest-driven, entry points).
- Agent/skill bundles; reviewer agent.
- Metrics (duration, tokens, cost), richer status visualizations, run history.
- Migrations, backup/restore, `doctor` diagnostics.
- Optional worker split (separate process) and Postgres/Redis backends behind interfaces.
- Multi-repo runs and, later, concurrency.

Delivered early (see ADR 0014): persistent agent sessions per run and the static-checks gate
with a fix loop and human escalation (`checks`/`verify` phases).

## Milestone 3 — Planning as a first-class workflow *(implemented; release verification pending)*

**Goal:** an idea goes in, small well-clustered issues come out — drafted by an agent,
confirmed by a human, filed on the work tracker.

- A second workflow on the same runner: `RunCreate(workflow="plan")` executes the plan
  graph (`intake → interview → clarify → confirm → file → done`) while `implement` runs
  the coding pipeline unchanged.
- The planner agent: its own skill, its own `factory/planner` alias behind a
  cheap-but-effective default model, the same per-agent model override, interview prompts,
  and a result protocol that carries drafted issues.
- The interview loop closes only from both sides: agent questions one at a time until
  nothing material is missing; the human confirms the breakdown button-only or sends it
  back with revision feedback (ADR 0019 rules apply — nothing destructive).
- The issue-tracker connector: `IssueTracker` protocol + registry,
  `OPENFACTORY_ISSUE_TRACKER` config, GitHub built in, Jira/Azure-style connectors
  addable without graph changes (ADR 0020).
- The cockpit: a workflow picker, workflow-specific phase graphs, filed-issue cards grouped
  by cluster, `run.issues`/`issue.created` events.

Acceptance criteria:
- [x] A plan run interviews (question interrupt), proposes, and files exactly after
  confirmation; refusing re-enters the interview with the human's feedback (graph tests
  against the fake tracker).
- [x] The run's `issue_links` are persisted (and survive partial tracker failures),
  surfaced in the cockpit with links back to the tracker.
- [x] The implement workflow is unchanged by the second graph (regression test).
- [ ] A real GitHub repository filing round-trip, verified from a clean machine.

## Non-goals (for now)

- A hosted multi-tenant SaaS.
- Replacing GitHub/Jira UIs.
- Letting agents talk directly to users outside the cockpit.
