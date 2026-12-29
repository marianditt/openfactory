# OpenFactory

**A cockpit-driven factory for agentic software development.**

OpenFactory turns a task or issue into reviewed code — or a feature idea into a plan of
small, well-scoped issues. You describe the work in the **cockpit**; a pipeline runs a
team of agents in an isolated workspace — a read-only orchestrator is the hub of every
round, routing to a tester that writes the tests that would falsify the change, an
implementer that codes it (both reporting their results back), or, once the work is
complete, deciding the commit with its message and merge-request title, while a
implementation reviewer judges the result before anything publishes — and
brings it back as a diff and a pull request for you to review, or as a set of issues
filed on your tracker, one per planned step and all sharing the plan's label.

Every question any agent has, and every decision that needs approval, comes back to the
cockpit — so you stay in control without babysitting a terminal.

## How it works

1. **You submit work** in the cockpit: a task to implement, an open GitHub issue to
   resolve, or a feature idea to plan.
2. **OpenFactory runs it as a relay** — in an isolated workspace, one commit for the
   whole run:
   - the **orchestrator** is the read-only hub of every round: it reads the
     task or issue, failed gate reports, implementation reviewer feedback, rebase-conflict
     reports, and each delegate's report-back, then routes one of three ways —
     a brief to a delegate, or the commit decision once the relay's work is
     complete, carrying the commit message, the version impact, and the
     merge request's title and description (it never writes
     code, tests, or a plan);
   - the **tester** writes, from the orchestrator's brief alone and before any code
     exists, the tests that would falsify a buggy implementation — and never sees
     the source;
   - the **implementer** codes from its own brief — and never sees a test path, so
     the tests that judge its work are written without it;
   - both delegates always report their results back to the orchestrator, which
     decides what happens next — including when the work is committed; the
     change lands as the run's single commit, is rebased onto the latest base,
     and passes both static-check gates;
   - the **implementation reviewer** judges the diff against the authoritative task or issue; its
     approval is what publishes.

   When checks fail, the implementation reviewer rejects, or a rebase conflicts, the raw report goes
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

OpenFactory works in an isolated workspace, with the AI accounts you connect.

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

Then open the cockpit (default `http://localhost:5173`). **Setup** leads you through three steps:

1. **Connect an AI account.** Sign in with OpenCode (free models, Go, or pay as you go) or with
   Claude (a subscription or an Anthropic Console account). The sign-in is the provider's own, and
   OpenFactory never sees your password or key.
2. **Connect your repository.** You need a fine-grained GitHub token with Contents, Issues, and
   Pull requests access. Setup links to GitHub's form with these permissions filled in.
3. **Choose the quality**: Economical, Balanced, or Best quality.

You can change all of it later under **Settings**, without a restart.

> **Keep it private.** OpenFactory has no user accounts. Run it on your own machine or on a server
> that only you can reach, for example behind a VPN. Never expose its ports to the internet.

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

One version tags the CLI binary, the backend, cockpit, and sandbox images. Upgrade from the terminal with
`openfactory upgrade`, or from the cockpit: **Settings > System** shows the running version, checks
for the latest release, and can roll the stack to it (the cockpit reconnects and shows the new
version). The CLI binary upgrades itself with `openfactory upgrade`.

Coming from an earlier release? See [Upgrading](docs/upgrading.md).

To start over, `openfactory reset` removes the state directory, OpenFactory's Docker artifacts, and
the stored AI logins; add `--keep-data` to keep run history/workspaces, or
`--no-docker` to skip Docker cleanup. `openfactory uninstall` goes further and also removes the
command and its shell completions. Neither ever requires sudo.

## Using the cockpit

The cockpit is the single place to set up and work with OpenFactory:

- **AI accounts** (Settings) — connect accounts and see how much of your limits is used.
- **Repository** (Settings) — connect the repository and choose the checks a change must pass.
- **Agents** (Settings) — choose the quality level, or each agent's own list of models.
- **Runs** — submit work and follow its progress. The composer picks the workflow:
  **Implement** (code the change, tested before you review it) or **Plan** (interview
  the idea, file one issue per planned step).
- **Run detail** — see live activity, changes, and the resulting pull request; for a plan
  run, the issues the planner filed with links back to your tracker; cancel
  the run from here if it goes off the rails, even mid-phase.
- **Inbox** — answer questions and review decisions that are waiting on you.
- **Settings** — the pages above, the running version, and upgrades.

When OpenFactory needs your input, the run pauses and the request appears in the
Inbox until you respond.

## Connect a repository

Use **Settings > Repository**. You can switch the repository at any time, and define its checks
there or let OpenFactory find them.

For a GitHub repository, pick an open issue in the composer (or just type a task).
OpenFactory pulls the issue's content itself and the relay works from it, prepares an
isolated workspace, opens a pull request with the result, and asks for your
review in the cockpit before merging — merging the PR closes the issue. A plan run files
its confirmed issues in the repository instead, one issue per planned item, each labeled
with the plan's goal title.
Repository credentials stay with OpenFactory — the agents never see them.

## AI accounts and limits

Connect one account or several. Every agent has a list of models across them. When one reaches its
limit, the agent continues with the next, keeps the work done so far, and returns to its preferred
model later. When all are used up, the run pauses and the Inbox tells you when it can go on. Details
and how to customize it: [AI accounts and models](docs/ai-accounts.md).

You use each account under its provider's terms. Free models may use your prompts and code to
improve the provider's models; the cockpit marks them.

## Safety

The agents are treated as untrusted. Each runs in an isolated container, sees only its role's part
of the repository, has no shell, and reaches only its AI provider. It never receives your GitHub
credentials. The provider's own program in that container does hold the login of its AI account,
which the agent's tools cannot open. See the
[security model](docs/architecture.md#7-security-model).

## Contributing

OpenFactory is built in the open. For development setup, tests, and extension points, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT — see [LICENSE](LICENSE).
