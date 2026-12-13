# OpenFactory

**An operating system for agentic software development.**

OpenFactory turns a task or issue into reviewed code. You describe the work in the
**cockpit**; a pipeline plans the change, runs a coding agent in an isolated workspace, and
brings the result back as a diff and a pull request for you to review.

Every question the agent has, and every decision that needs approval, comes back to the cockpit —
so you stay in control without babysitting a terminal.

> **Status:** Milestone 1 — GitHub pull requests, review/merge, and guided setup. See the
> [roadmap](docs/roadmap.md).

## How it works

1. **You submit a task** in the cockpit (optionally linked to an issue).
2. **OpenFactory runs it** — planning, coding, and checks happen in an isolated workspace.
3. **You review the result** — inspect the diff, answer questions, and approve, reject, or leave
   the pull request open.

Under the hood OpenFactory plans and executes the work in an isolated workspace and uses pluggable
connectors for repositories and models. See [architecture](docs/architecture.md) for the full
design.

## Get started

Install the OpenFactory CLI (see [Contributing](CONTRIBUTING.md) to build from source).

### Guided setup

Run `openfactory init` and follow the prompts. Setup is split into clear sections — project,
model, repository, checks, agents, review, network, and a summary — and uses selectable
presets, so you mostly pick from a list instead of typing values. It writes
`.openfactory/openfactory.yaml` and local settings; re-run it any time to change your
configuration. Every prompt explains where to get the value it asks for, including API keys
and tokens.

Everything OpenFactory generates lives under a single `.openfactory/` directory: the manifest,
the `.env` file with secrets, the Compose stack, the rendered model gateway config, connector
plugins, and runtime data. That makes it easy to identify, back up, Git-ignore, or delete. The
directory is safe to remove at any time — `openfactory reset` does exactly that.

Setup runs strict connectivity checks and reports the model the agent will actually use. On a
failed check you can correct the value, retry, or knowingly continue; the summary lets you go back
and change any section. Existing keys are shown as `***` and can be kept or replaced.

Setup asks for an OpenCode API key (create one in the Console: account menu → **Account →
Personal API keys**) and a GitHub token with Contents and Pull requests read/write — both are
required. Hosted OpenCode always needs the key; free Console models such as Big Pickle use a
separate, capped allowance and are not part of the Go API catalog. The one path without a model
key is a local Ollama or vLLM endpoint. The key comes before the model choice, so on a first run
the wizard lists the endpoint's full catalog — on Console that includes free models such as Big
Pickle — paged with "show more...", and there is nothing to type. For scripted setup, `--yes`
accepts `--coder-model` with any id the endpoint offers (paid or free, e.g. `big-pickle` on
Console); add `--help` for the other non-interactive options, or `--no-verify` for offline setup.

```bash
openfactory init
openfactory up
```

`openfactory up` starts OpenFactory and prints the cockpit address (default
`http://localhost:5173`). When you want to start over, `openfactory reset` removes the
`.openfactory/` directory; add `--keep-data` to keep run history and workspaces.

### Commands

| Command | What it does |
| --- | --- |
| `openfactory init` | Guided setup for a project. |
| `openfactory up` | Start OpenFactory and print the cockpit and API addresses. |
| `openfactory status` | Show services, health, the active model, and pending decisions. |
| `openfactory doctor` | Check the system, configuration, credentials, model/GitHub connections, and running services. |
| `openfactory logs` | Follow service logs. |
| `openfactory cancel [RUN_ID]` | Cancel a run — even one stuck in a loop; without an id, every active run. |
| `openfactory down` | Stop OpenFactory. |
| `openfactory reset` | Delete generated `.openfactory/` configuration and data. |

## Using the cockpit

The cockpit is the single place to work with OpenFactory:

- **Runs** — submit a task and follow its progress.
- **Run detail** — see live activity, changes, and the resulting pull request; cancel
  the run from here if it goes off the rails, even mid-phase.
- **Inbox** — answer questions and review decisions that are waiting on you.
- **Settings** — see the active runtime and connector configuration.

When OpenFactory needs your input, the run pauses and the request appears in the Inbox until you
respond.

## Connect a repository

During `openfactory init`, choose a repository connector and (for GitHub) provide access. You can
also set a default repository so new runs know where to work.

For a GitHub repository, submit a task with an optional issue reference (`#123` or an issue URL).
OpenFactory prepares an isolated workspace, opens a pull request with the result, and asks for your
review in the cockpit before merging. Repository credentials stay with OpenFactory — the coding
agent never sees them.

## Documentation

- [Architecture](docs/architecture.md) — components, data flow, state machine, security
- [API](docs/api.md) — REST + SSE contract
- [Agent runtime](docs/opencode-integration.md) — permissions, isolation, and configuration
- [Models](docs/models.md) — model connectors and the model gateway
- [Cockpit](docs/cockpit.md) — layout and interaction details
- [Roadmap](docs/roadmap.md) — milestones and acceptance criteria
- [ADRs](docs/adr/) — architecture decision records

## Safety

The coding agent is treated as untrusted. It runs in an isolated workspace with restricted access,
receives only short-lived model credentials, and never receives repository credentials. See the
[security model](docs/architecture.md#7-security-model).

## Contributing

OpenFactory is built in the open. For development setup, tests, and extension points, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
