# OpenFactory

**A cockpit-driven factory for agentic software development.**

OpenFactory turns a task or issue into reviewed code — or a feature idea into a plan of
small, well-scoped issues. You describe the work in the **cockpit**; a pipeline runs a
team of agents in an isolated workspace — a read-only orchestrator routes each round and
relays per-role briefs, a tester writes the tests that would falsify the change, an
implementer codes it, and a reviewer judges the result before anything publishes — and
brings it back as a diff and a pull request for you to review, or as a set of issues
filed on your tracker, one per planned step and all sharing the plan's label.

Every question any agent has, and every decision that needs approval, comes back to the
cockpit — so you stay in control without babysitting a terminal.

> **Status:** Milestone 4 — GitHub pull requests, review/merge, cockpit-driven setup, the
> plan workflow (idea in, a labeled plan of issues out), and the orchestrator-routed
> implement relay over a manifest-driven workspace layout. See the
> [roadmap](docs/roadmap.md).

## How it works

1. **You submit work** in the cockpit: a task to implement, an open GitHub issue to
   resolve, or a feature idea to plan.
2. **OpenFactory runs it as a relay** — in an isolated workspace, one commit for the
   whole run:
   - the **orchestrator** is the read-only entry point for every round: it reads the
     task or issue, failed gate reports, reviewer feedback, and rebase-conflict reports,
     decides which delegate acts next, and relays a focused brief (it never writes
     code, tests, or a plan);
   - the **tester** writes, from the orchestrator's brief alone and before any code
     exists, the tests that would falsify a buggy implementation — and never sees
     the source;
   - the **implementer** codes from its own brief — and never sees a test path, so
     the tests that judge its work are written without it;
   - the change lands as the run's single commit, is rebased onto the latest base,
     and passes both static-check gates;
   - the **reviewer** judges the diff against the authoritative task or issue; its
     approval is what publishes.

   When checks fail, the reviewer rejects, or a rebase conflicts, the raw report goes
   back to the orchestrator, which delegates the next round to the tester, the
   implementer, or both in sequence; if the delegation is unclear on a conflict, it
   asks you. Each role works behind an information barrier derived from the
   repository's own `openfactory.yaml` (`apps:` registry) — the one place that
   declares, per app, where source lives and which globs name its tests. A plan run,
   by contrast, interviews you first: the planner asks about anything unclear,
   proposes a plan — a labeled group of issues, one per step — and files them only
   after you confirm it.
3. **You review the result** — inspect the diff, answer any agent's question (the
   card says who asked, and your answer returns to that agent), and approve, reject,
   or leave the pull request open; or read the issues the planner filed and follow
   their links.

Under the hood OpenFactory executes the work in an isolated workspace and uses pluggable
connectors for repositories, issue trackers, and models. See
[architecture](docs/architecture.md) for the full design.

## Get started

Install OpenFactory with the installer — the only requirements are Linux and Docker:

```bash
curl -fsSL https://raw.githubusercontent.com/marianditt/openfactory/main/scripts/install.sh | sh
openfactory up
```

`openfactory up` initializes the factory on first run, then starts or updates it. It never
builds images: the backend, cockpit, and sandbox are pulled from ghcr.io, pinned to the
installed CLI's release. It writes everything OpenFactory generates under a single state
directory — `<repo>/.openfactory/` when run inside a source checkout,
`${XDG_DATA_HOME:-~/.local/share}/openfactory` otherwise — so state is easy to identify,
back up, or delete. The directory is safe to remove at any time — `openfactory reset`
does exactly that, without sudo.

The factory boots **disconnected**: it has no repository and no agent runtime, so its functions
stay disabled. Open the cockpit (default `http://localhost:5173`) and use **Settings > Connectors** to:

1. **Connect a repository.** For GitHub, provide a fine-grained token with Contents,
   Issues, and Pull requests access. The token is validated live and written only to the
   state directory's `.env`.
2. **Connect an agent runtime.** Pick a provider (OpenCode today) and paste its API key. The key
   is validated against the provider before it is saved.

Once both are connected the factory is activated. Coding agents, their models, repository and
runtime switches, and runs are all managed here — not in the CLI. Settings are repeatable: switch
the repository, runtime, or an agent's model at any time without restarting the stack.

```bash
openfactory up       # initialize, start, or update
openfactory down     # stop
```

### Commands

| Command | What it does |
| --- | --- |
| `openfactory up` | Initialize the factory on first run, then start or update the stack. |
| `openfactory down` | Stop OpenFactory. |
| `openfactory status` | Show services, health, version, and pending decisions. |
| `openfactory doctor` | Check Docker, the state directory, and the running services. |
| `openfactory reset` | Delete generated state and OpenFactory Docker artifacts — never sudo. |
| `openfactory upgrade` | Upgrade the CLI binary and the factory stack to the latest release. |
| `openfactory uninstall` | Remove OpenFactory without remains (contains reset). |

### Releases and upgrades

Every push to `main` publishes a release: one semver tags the CLI binary, the backend, cockpit,
and sandbox images, and the rendered Compose stack. Upgrade from the terminal with
`openfactory upgrade`, or from the cockpit: **Settings > System** shows the running version, checks
for the latest release, and can roll the stack to it (the cockpit reconnects and shows the new
version). The CLI binary upgrades itself with `openfactory upgrade`.

To start over, `openfactory reset` removes the state directory and OpenFactory Docker artifacts
(containers, networks, volumes, images); add `--keep-data` to keep run history/workspaces, or
`--no-docker` to skip Docker cleanup. `openfactory uninstall` goes further and also removes the
command and its shell completions. Neither ever requires sudo.

## Using the cockpit

The cockpit is the single place to set up and work with OpenFactory:

- **Connectors** (Settings) — activate/manage the repository, agent runtime, model connector, and per-repo static checks.
- **Runs** — submit work and follow its progress. The composer picks the workflow:
  **Implement** (code the change, checks-gated, merged by review) or **Plan** (interview
  the idea, file one issue per planned step).
- **Run detail** — see live activity, changes, and the resulting pull request; for a plan
  run, the issues the planner filed with links back to your tracker; cancel
  the run from here if it goes off the rails, even mid-phase.
- **Inbox** — answer questions and review decisions that are waiting on you.
- **Agents** (Settings) — see agents grouped by workflow and choose each agent's model.
- **Settings** — factory status and navigation to connectors/agents.

Runs and model changes are blocked with guidance until Connectors has both a repository and an
agent runtime. When OpenFactory needs your input, the run pauses and the request appears in the
Inbox until you respond.

## Connect a repository

Use **Settings > Connectors** in the cockpit to connect a repository; for GitHub, provide the token there. You can
switch the repository at any time. Static checks are configured per repository there (discover or edit commands).
The factory owns its agents — the orchestrator, tester, implementer, and reviewer of the implement
workflow, plus the planner of the plan workflow. You cannot add agents or edit their skills
(each skill is a factory-owned contract, shown read-only in Settings > Agents), but you pick
each agent's model there.

For a GitHub repository, pick an open issue in the composer (or just type a task).
OpenFactory pulls the issue's content itself and the relay works from it, prepares an
isolated workspace, opens a pull request with the result, and asks for your
review in the cockpit before merging — merging the PR closes the issue. A plan run files
its confirmed issues in the repository
instead — through the pluggable issue tracker (`OPENFACTORY_ISSUE_TRACKER`; GitHub built
in), one issue per planned item, each labeled with the plan's goal title.
Repository credentials stay with OpenFactory — the agents never see them.

## Repository layout

The repository is itself an `apps:` layout manifest — the same contract OpenFactory
enforces on the repositories it runs:

```
src/backend/     the Python control plane (tests: src/backend/tests/**)
src/cli/         the openfactory CLI, Go (tests: src/cli/**/*_test.go)
src/frontend/    the cockpit, React + TypeScript (tests: src/frontend/src/**/*.test.{ts,tsx})
docker/          the agent and gate sandbox images
docs/            architecture, API, agent runtime, models, cockpit, roadmap, ADRs
```

## Documentation

- [Architecture](docs/architecture.md) — components, data flow, state machine, security
- [API](docs/api.md) — REST + SSE contract
- [Agent runtime](docs/opencode-integration.md) — permissions, isolation, and configuration
- [Models](docs/models.md) — model connectors and the model gateway
- [Cockpit](docs/cockpit.md) — layout and interaction details
- [Roadmap](docs/roadmap.md) — milestones and acceptance criteria
- [ADRs](docs/adr/) — architecture decision records

## Safety

The agents are treated as untrusted. Each runs in an isolated workspace with restricted
access, sees only the role's view of the repository, receives only short-lived model
credentials, and never receives repository credentials. See the
[security model](docs/architecture.md#7-security-model).

## Contributing

OpenFactory is built in the open. For development setup, tests, and extension points, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
