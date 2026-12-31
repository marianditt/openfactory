# Upgrading

## What is cleaned up after an upgrade

The backend of an installed release removes what the running version does not use. It does this in
the background after each start, once the upgrade helper has exited. If the helper still runs after
10 minutes, the next start cleans up. Rolling back to an earlier release is not supported. A source
checkout and testing mode remove nothing.

**Removed**

- Stopped containers of OpenFactory that are not part of the current stack.
- Unused networks and volumes of OpenFactory.
- Unused images of OpenFactory: earlier releases of the backend, cockpit, agent, and checks images,
  superseded `openfactory-claude-code` images, and `openfactory-tools` images built on a replaced
  checks image.
- `compose.yaml.bak` in the state directory. A cockpit upgrade no longer creates it.

"Of OpenFactory" means that the object has the label `openfactory.managed=true`, or, for containers,
networks, and volumes, the label of the factory's Compose project. An image must also be in one of
OpenFactory's own repositories.

**Kept**

- Settings, the database, run data, and resumable sessions.
- The AI logins of supported accounts.
- The current stack with its networks.
- The images of the running release, images you configured, such as `OPENFACTORY_CHECKS_IMAGE`, and
  `openfactory-tools` images built on the current checks image.
- Everything a container still uses, and containers of runs.
- All other images, and all Docker objects without those labels.

Nothing is removed by force. A removal that Docker refuses is listed, with everything removed, in
the diagnostics entry `backend.upgrade_cleanup`.

## To the release with source rules

The quality gate now also checks Python, JavaScript, and TypeScript with OpenFactory's own
[source rules](source-rules.md).

**What you do**

- Nothing to set up. `openfactory up` pulls the new `openfactory-quality` image.

**What changes**

- The first run on an existing project may report many new findings, also in code the run did not
  touch. All of them are fixed in that run; it asks you when the attempt limit is reached.
- Quality results have a new format: `rule` and `message` replace `metric`, `measured`, and `limit`.
  Results of earlier runs stay readable. A script of yours that reads them needs the new fields.

## To the release with only its own languages

OpenFactory knows Python, Go, JavaScript, and TypeScript. It no longer finds the checks and tests of
Rust, Java, Kotlin, .NET, C, C++, and ROS 2 projects, and does not measure their functions. A run says
which apps it cannot check. See [ADR 0054](adr/0054-only-the-factorys-own-languages.md).

## To the release with one folder per step

Every step of a run now leaves its messages, files, and activity in a folder of its own, and the run
page shows them all. See [ADR 0048](adr/0048-one-folder-per-step.md),
[ADR 0050](adr/0050-every-step-leaves-its-result.md), and
[ADR 0052](adr/0052-activity-is-a-file-of-its-step.md).

**What you do**

- Finish or cancel running work before you upgrade. A run that an earlier release cancelled can be
  retried, but its verification cannot be resumed.
- If a script of yours reads `GET /api/runs/{run_id}/reports`, use
  [`GET /api/runs/{run_id}/steps`](api.md#get-apirunsrun_idsteps) and `GET /api/runs/{run_id}/files/{file}`
  instead.

**What changes**

- The run page shows the steps of a run with all their files. The log and the **Reports** page are gone.
- Runs from earlier releases show "Not recorded".
- The event stream has no agent output, no check output, and no `phase.started` or `phase.finished` any
  more. Read the run's steps and their [activity](messages.md#activity-what-happened-while-a-step-ran);
  the event `step` says when there is more.
- The tester and the implementer ask the orchestrator instead of you. See
  [ADR 0045](adr/0045-delegates-ask-the-orchestrator.md).
- Every decision takes a remark, also the pull request review, where it becomes a comment on GitHub.
  **Leave open** is gone: approve or reject the pull request, or let the run wait. See
  [ADR 0046](adr/0046-every-decision-takes-a-remark.md).
- An `@` with an agent's name in your words, such as `@tester`, makes sure that this agent gets them.

## To the release that knows languages

OpenFactory chooses the commands for checks and tests itself. See
[where the checks come from](agents.md#where-the-checks-come-from).

**What you do**

1. Finish or cancel running work before you upgrade.
2. Remove `checks:` from `openfactory.yaml` and `OPENFACTORY_CHECKS` from `.env`, if you use them.
3. Make sure each app has the project file of its language, such as `pyproject.toml` or
   `package.json`, and that linters and type checkers are declared in it.

**What changes**

- The saved checks, the preparation command, and **Find checks** are gone. Saved checks stay in the
  database but are no longer used.
- Steps that only a Makefile knows no longer run. Make them tests of the project.
- The reports page shows how many tests ran and offers their results as JUnit XML.
- A run asks you after rounds without progress, not after a fixed number of failed rounds.
- A repository provider plugin no longer needs `root_files`.

## When the cockpit cannot upgrade ("Read-only file system")

Up to version 5.0.0, an upgrade from the cockpit made the next one fail. Upgrade once in a
terminal, outside of a checkout of OpenFactory's own source:

```bash
cd ~ && openfactory upgrade
```

Upgrades from the cockpit work from then on. Settings, accounts, and runs are kept.

## To the release with the reports page

Agents now get the complete output of every check and test, and each run has a **Reports** page.
See [ADR 0043](adr/0043-gate-results-as-files.md).

**What you do**

- Finish or cancel running work first. A run that waits at a failed gate cannot continue after the
  upgrade.
- If a script of yours reads `GET /api/runs/{run_id}/quality-report`, use
  `GET /api/runs/{run_id}/reports` instead.

**What changes**

- Agents fix every definite defect they find, whoever caused it. The first runs on an existing
  project can change more than their task.
- Reports are kept from this release on. Earlier runs show none.

## To the release where the orchestrator sets the test globs

Upgrade as usual. Only if you use your own image in `OPENFACTORY_AGENT_IMAGE`, rebuild it from the
new `ghcr.io/marianditt/openfactory-agent`: the agents' tools are now one program,
`factory-tools`, in place of `bulkfiles`.

## To the release with two named reviewers

The reviewer of a finished change is now the **implementation reviewer**, next to the **plan
reviewer**. It sees everything you answered in the run and follows your decisions. See
[ADR 0040](adr/0040-reviewer-sees-the-humans-answers.md).

**What you do**

- Finish or cancel running work first. A run that waits on the reviewer's question or rejection
  cannot continue after the upgrade.
- If a script of yours reads the API, use `implementation_reviewer` instead of `reviewer`.

**What changes**

- Your model choices and the history of earlier runs are kept.

## To the release with Lizard 1.26.2

The quality gate now reads TypeScript correctly.

**What you do**

- Nothing to set up. `openfactory up` pulls the new `openfactory-quality` image.

**What changes**

- Findings at line 0, which named no function and could not be fixed, are gone.
- The next run on a TypeScript project may report long or complex functions that the gate missed
  before, also in code the run did not touch.

## To the release with the quality gate

Every run now checks the whole project for complexity and duplication, between the checks and the
tests. See [ADR 0039](adr/0039-factory-owned-quality-gate.md).

**What you do**

- Nothing to set up. `openfactory up` pulls the new `openfactory-quality` image.

**What changes**

- The first run on an existing codebase may report many findings, also in code the run did not
  touch. All of them are fixed in that run; it asks you when the attempt limit is reached.
- Test files and source are compared only among themselves. Tests may repeat what the source
  contains, as far as `openfactory.yaml` declares them as tests.
- The limits cannot be configured, and analyzer files or comments in the project have no effect.
- Projects without checks are now rebased before review too.
- The cockpit offers the full quality report as a download.
- Analyzer versions change only through a release.

## To the release with messages

Agents hand in their results through tools instead of a line at the end of their answer. See
[how agents run](agents.md#handing-in-a-message).

**What you do**

- Finish or cancel paused runs before you upgrade. They cannot continue afterwards.

**What changes**

- The log of an older run shows the `OPENFACTORY_RESULT:` lines that its agents wrote.

## To the release with project tools

The image of the checks no longer contains Python, Node, or Go. Each project declares its tools in
its own `mise.toml`, and OpenFactory installs them. See
[the project's tools](agents.md#the-projects-tools).

**What you do**

- Nothing, usually. When a repository has no `mise.toml`, the next run's agents write it as part
  of their change. To keep it out of an unrelated change, start a run for it first: "Declare this
  project's tools in `mise.toml`."
- If you use your own image in `OPENFACTORY_CHECKS_IMAGE`, base it on the new
  `ghcr.io/marianditt/openfactory-gate`, or remove the setting and declare the tools instead.

**What changes**

- The first checks after a change to the tools take a few minutes longer. Later ones reuse them.
- Failed preparation commands go to the agents. A run asks you only when Docker cannot run the
  checks.
- **Find checks** proposes only commands the repository defines itself, also before the first run.
- A repository provider plugin must implement `root_files` and no longer needs `export_tree`.

## To the release with AI accounts

This release changes how agents reach their models. Upgrade as usual, then sign in once.

**What you do**

1. Finish or cancel running work. A run that was paused continues after the upgrade, but its
   agents start new conversations.
2. Upgrade in **Settings > System** or with `openfactory upgrade`.
3. Open **Settings > AI accounts** and connect the accounts you want to use.
4. Check **Settings > Agents**. Your earlier model choices are kept. Choose a quality level if you
   prefer the new defaults.

**What changes**

- API keys are gone. OpenFactory removes the old ones from its `.env` and does not copy them into
  the new sign-in. You can delete them at the provider.
- Custom OpenAI-compatible endpoints and model connector plugins are no longer supported.
- The sandbox images follow the installed release. Earlier versions stayed on the images of the
  first install. An image of your own in `OPENFACTORY_AGENT_IMAGE` or `OPENFACTORY_CHECKS_IMAGE`
  is kept.
- The API refuses requests from other websites. If you serve the cockpit from a different host
  than the API, put both behind one address.
- The login is now available to the program in the agent's container. See the
  [security model](architecture.md#7-security-model).

The upgrade changes the database. To go back to an older release, restore a copy of the state
directory from before the upgrade.
