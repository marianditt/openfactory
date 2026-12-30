# How agents run

Every agent runs headless in a container, with one of the programs described in
[AI accounts](ai-accounts.md). This page describes what is the same for all of them.

Everything an agent gets and gives is a file. It reads the **run dossier** under `.openfactory/run/`
(ADR 0033), and it hands in one [message](messages.md) through a tool, which the factory stores in the
step's folder (ADR 0049). The command line carries a short prompt that names the round's inbox file
and those tools.

## The six roles

Four agents form the relay of the **implement** workflow; two work in the **plan** workflow. Each
has its own skill, models, view of the workspace, and conversation per run.

| Role | Writes | Ends a round with |
| --- | --- | --- |
| orchestrator | nothing (read-only) | `send_task`, `send_commit`, or `ask` |
| tester | declared test paths only | `send_result` or `ask` |
| implementer | anything except declared test paths | `send_result` or `ask` |
| implementation reviewer | nothing (read-only) | `send_result` or `ask` |
| planner | nothing (read-only) | `send_plan` or `ask` |
| plan reviewer | nothing (read-only) | `send_result` or `ask` |

## One round

1. The runner picks the first usable model of the role ([when a limit is
   reached](ai-accounts.md#when-a-limit-is-reached)).
2. It writes the round's inbox and builds the role's **view**: a directory with exactly the files
   the role may see (ADR 0034). The workspace itself is never mounted.
3. The adapter translates the role's access rules into its program's configuration.
4. A new container runs the program once and continues the role's conversation.
5. The changed files are merged into the workspace, also after a failure. The graph then compares
   the workspace before and after the round and checks the changes against the role's view. That
   covers the whole round, whichever models worked on it.

The view contains, beside the repository's files:

```
.openfactory/skill.md                 # the role's contract
.openfactory/run/                     # the run dossier, kept in the workspace
  orchestrator/peers/{README,tester,implementer}.md   # hub only
  <role>/view.md                      # the role's file listing, per round
  <role>/memory.md                    # written by the agent, per run
  <role>/frames/NNNN-inbox.md         # what the round is about, and which messages to read
  <role>/steps/0000-human/out/task.json # what you asked for, for every role
  <role>/steps/NNNN-<step>/out/*      # what the role handed in and was given: messages, outputs, the diff
  <role>/steps/NNNN-<step>/memory.md  # its memory as each of its steps left it
```

A view receives only the acting role's own directory, and only `memory.md` is
taken back. The files under `steps/` are copied unchanged from the run's
[step folders](adr/0048-one-folder-per-step.md). The dossier never reaches git.

A repository's own agent instructions, settings, hooks, and tool servers (`AGENTS.md`,
`CLAUDE.md`, `.claude/`, `.opencode/`, `.mcp.json`, and the like) are neither loaded nor shown to
agents, and a commit never changes them.

## Tools

Agents read, list, and search files. The implementer and the tester also edit files. Nobody has a
shell or web access. The rules are allow-lists, so a tool added by a new version of a program
stays unavailable. They are defense in depth: what a role must not see is absent from its
container.

The factory's own tools come from a small MCP server (`src/agent-tools/`) in the agent image, the
same for every program. Every role has those that [hand in its messages](#handing-in-a-message), and
three roles have one more.

The implementer and the tester have `bulk_files`, to move, copy, rename, and delete many files at
once. It accepts paths relative to the workspace only, refuses links, follows the role's
scope, checks the whole batch before it changes anything, and undoes the batch if a step fails.

The orchestrator has `set_test_globs`, to change which files of an app are its tests or to register
a new app in `openfactory.yaml` (ADR 0041). It refuses a change that would turn an existing source
file into a test or a test into source, names the files, and says what to do instead. The change is
part of the run's commit, so you review it with the pull request.

## Skills

The skill is the selected role's complete contract, and it is **factory-owned and
immutable**: it is a constant in the factory's source (`agents/skills.py`), written
verbatim into the role's view. There is no operator-editable file behind it — `up`
seeds nothing, and the factory never reads a skill from disk. The cockpit shows each skill
read-only under **Details**; the only operator decision per agent is its models.

Each skill is the only place a policy or a protocol shape lives. The skills are
self-contained — nothing in them refers to another document — and ordered general to
specific: identity and always-rules first, **the dossier** (the role's files and its
memory protocol), the role's view and round policies next,
how a round ends last. Concretely:

- **Identity and boundaries** — who the agent is inside OpenFactory, what the
  automation owns around it (commits, pushes, PRs, and the checks; relaying questions;
  filing the issues), the sandbox's deliberate limits, the factory-managed files it
  must never touch, and the standard for its own output: professional, concise,
  relevant only.
- **The dossier (ADR 0033)** — "Your files": where the round arrives (the inbox file
  the frame names), where the original order lives (`steps/0000-human/out/task.json` — every role's
  context; a delegate's instruction is always its task), the recomputed `view.md`,
  the immutable frames as the look-back record, and the **memory protocol**: one
  `memory.md` per role, per run, fully replaced every round — keep what matters,
  drop what doesn't, correct what was wrong — strictly private, the only file the
  agent may write, kept as each step left it, and always outranked by the
  current round. The orchestrator additionally carries `peers/` — the tester's and
  implementer's own contracts, verbatim — and reads one before relaying to that role;
  the implementation reviewer is a black box in both directions and its contract never crosses out.
- **Role views** — the implementer learns the tests are the tester's: every declared
  test path and `mise.test.toml` are outside its view, never to be read or written. The tester
  learns the reverse: it writes only there, and the source is
  deliberately absent from its view. The orchestrator, implementation reviewer, and planner read the
  full repository — every role's listing is recomputed from
  the live workspace on every round, so they see every change — and the read-only
  roles have no
  tool to edit files: every `edit` is denied but their own memory file, no `shell`
  is ever granted, and the bulk file tool is not injected for them. Only the
  orchestrator can change something, the test globs, through `set_test_globs`.
- **Round policies** — the orchestrator is the read-only hub every round flows
  through: its inbox receives the raw task/issue text, gate reports, implementation reviewer feedback,
  rebase conflicts, and each delegate's result — never another role's session —
  then routes one of three ways: a delegate round for `tester` or `implementer` with a
  task of its own, or the commit — the relay's completion signal, carrying the commit
  message, the version impact, and the pull request's title and description. Both
  delegates work only from their task (never raw reports, never another delegate's
  result) and always report back to the hub. Every role asks at most one
  question per round, only when the answer would change what it does, and never
  forces a solution to something it cannot solve. **The delegates ask the
  orchestrator, never the human**: it knows the code and answers with the asker's
  next task (ADR 0045). To make most questions unnecessary, its tasks give both delegates the same
  interface: where it is, its complete signature, and its types. The orchestrator asks the human only what the repository
  and the prompt cannot settle. A rebase-conflict
  round is delegated by the orchestrator; the human is asked only when the delegation
  is unclear, and committing is not an option while the conflict is unresolved — a
  decision that ignores that escalates to the human instead of executing. The
  implementation reviewer judges against the **authoritative prompt** — the
  original task or issue — as amended by everything the human answered in the run,
  whichever agent asked (ADR 0040). Its inbox carries those answers beside the run's
  diff. It asks the human instead of rejecting when only they can settle the point. The planner's interview
  and item-balance rules are unchanged from before.
- **The end of a round** — one call of a tool. The skill never repeats the format, because each tool
  describes its own.

The prompt of every round only names the skill, the inbox file, and the tools, so an agent meets
every fact exactly once.

## Handing in a message

An agent ends its round by calling a tool. What it only writes as an answer is shown in the log and
never read as a result.

1. **The tool checks the format at once.** A wrong call is refused with every field at fault, such as
   `problems[0].file: is missing`, and the agent corrects it in the same conversation. The formats are
   generated from the [message types](messages.md) (`agents/tools.py`), so they are defined once.
2. **The factory checks again when the program has ended**, also what only the state of the run can
   tell: no commit while a question is open, no approval with problems.
3. **It completes the message** with what no agent has to report: the header, the ids of problems, the
   step a task answers, and a delegate's changed files, compared before and after the round. A change
   outside the role's view is never accepted; the run asks the human (origin `view_violation`).
4. **It stores the message** in the `out/` folder of the step, such as
   `0003-orchestrator/out/task.json`. State carries only that path, and `step.json` of a later step
   names it under `received`.

An agent that hands in nothing valid gets **a second attempt** in the same conversation. The reason is
a "Correction" section of its next inbox, beside the round's original input. When that fails too,
the human decides (origin `protocol_breach`). Nothing is counted, and **Continue** repeats the round.
Nothing is ever guessed from text.

A task may name relevant paths, also declared test paths for the implementer or source paths for the
tester; only file *content* is gated by the role views. A `send_commit` while a rebase conflict is
unresolved is never executed: it escalates instead.

An implementation reviewer's rejection names for each problem which delegate has to act. The
orchestrator reads it and decides who works next. A plan becomes one issue per task, with a label
derived from its goal.

A question of the tester or the implementer goes to the orchestrator's inbox and stays open
until that delegate has its next task; a `send_commit` before that is not valid and gets
the second attempt above. A round that ended with a question counts towards the delegate's
round limit.

The graph turns an `ask` of every other agent into a LangGraph `interrupt()`. On
resume the answer is passed back into the **asking agent's own session** — the
`clarify` node routes on the role tag the interrupt carries, so the answer joins the
next round's inbox as its "The human's reply" section and
that agent's conversation alone. This keeps every
send one-shot while still supporting human-in-the-loop through the cockpit.

## Conversations

Each role has one conversation per run and never continues another role's. Its state is in
`data/agents/<run>/<agent>/`. A conversation continues while model, account, and sign-in stay the
same. After a switch of the model a new one starts, and the inbox tells the agent that it takes
over and which files were already changed.

Where the conversation itself is stored depends on the program: in the run's own directory, or in
the account's storage. Either way it is deleted when the run ends. A startup check removes what a
crash left behind and keeps the conversations of runs that can still continue.

## The checks gate

After the run's single commit is rebased onto the latest base, the graph runs the project's
**checks** in containers of their own: with a copy of the workspace, but no login and no
conversation. Every gate round also gets a throwaway privileged `docker:dind` sidecar, so e2e
suites can build images and run containers via `DOCKER_HOST` without the gate ever touching the
host daemon.

- **precommit** (`checks` phase) runs on the rebased commit — lint, format, typecheck.
- **prepush** (`tests` phase) runs after `checks` on the same commit — heavyweight suites.

A round has three steps:

1. **Tools.** What the project declares is installed, once per list ([below](#the-projects-tools)).
2. **Install.** Each project's dependencies are installed once.
3. **Checks.** Each check runs in a container of its own.

The containers of one round share the staged workspace copy and a home directory; both start
fresh and are discarded with the round. What setup installs in either place is visible to the
checks. The root filesystem is read-only.

Tools or dependencies that cannot be installed are failed gates like any other: the agents
own the files behind both. Only when Docker itself cannot run the checks are they not at fault.
The run then asks the user at once (`origin` `unavailable`), and no attempt is counted. **Try
again** goes back through the rebase.

A failed gate loops back to `orchestrator`. Its inbox names the gate's `result.json`, which lists
every command and how it ended, and the files with the complete outputs; no other role's view contains these files,
and the human finds them on the run's reports page. A test step also leaves its results as JUnit
XML, and the round counts them. The orchestrator sends a fresh task to the
delegate that should fix it, and the rounds amend the single run commit, re-rebase and
re-run both gates. Every check runs (no early exit), and the
human's escalation decision names the failed ones. Raw output and file content never
reach a delegate — only the orchestrator's task does. It describes a failed test to the
implementer as behavior, expected and actual, and never names the test.

Implementation reviewer rejections and stopped rebases spend one attempt on the shared
`OPENFACTORY_ATTEMPTS` counter (default 5). A failed gate does too, unless it made progress: fewer
problems than this gate ever had in the run. A question never counts as an attempt. When the bound
is reached, the `escalation` node pauses on an `escalation` interrupt whose payload names
the failing loop's `origin` — `checks`, `tests`, `unavailable`, `implementation_reviewer`, `conflicts`, `delegates`,
`conflict_ignored`, `view_violation`, or `protocol_breach` — and offers
**Continue** (resetting every counter and re-entering `orchestrator` with the same failure
context) or **Cancel** (which ends the run as `cancelled`), optionally beside the
human's remark for the next round. Rebase conflicts go to
`orchestrator` like any other failure loop, so they can escalate too. The relay itself is
bounded the same way: more calls to either delegate than the bound without a commit decision
escalates with origin `delegates`. And a `commit` decision that ignores an unresolved
conflict is never executed: the first violation escalates at once with origin
`conflict_ignored`, uncounted — its Continue is surgical, clearing only the violation flag
while the counters keep their counts. A delegate whose real file changes cross its role
view escalates the same way, at once and uncounted, with origin `view_violation`; its
Continue clears only the violation flag with the offending files still in place. A role
that still hands in nothing valid at its second attempt escalates with
origin `protocol_breach`, also uncounted; its Continue clears only the breach flag and
returns to that role with the human's remark.

### The project's tools

The image of the checks (`docker/checks`) contains no language, only what every project needs: Ubuntu 24.04 with Git, make, a C and C++ compiler, curl, the Docker client, and
[mise](https://mise.jdx.dev), which installs the rest. A project declares its tools and system
packages in two files at its root:

| File | Declares | Owner |
| --- | --- | --- |
| `mise.toml` | what the project is built and run with | implementer |
| `mise.test.toml` | what only its tests need | tester |

```toml
[tools]
node = "24"
"npm:typescript" = "5"

[bootstrap.packages]
"apt:libusb-1.0-0-dev" = "latest"
```

Users do not have to write them: when a project has none, the orchestrator has the implementer
create it. The files are part of the change, so they are reviewed and merged like code.

- **Installed once.** The first round with a new list runs `install-tools` as root in a container
  that sees only the two files, and saves the result as the image `openfactory-tools:<hash>`.
  The hash covers both files and the base image. The newest five images are kept.
- **Isolated.** Another list is another image. A run that changes the tools affects no other run
  until its change is merged.
- **Nothing on the side.** Checks run with `mise exec` and never install a missing tool. A tool
  that nobody declared is "command not found".
- **Versions.** A list is installed again only when it changes, so `latest` means the latest at
  that time.
- **Licenses.** Agents never accept a license for the user. They ask first.

Each role knows what it needs, and no more:

| Role | `mise.toml` | `mise.test.toml` | Check commands |
| --- | --- | --- | --- |
| Orchestrator, implementation reviewer | reads | reads | sees |
| Implementer | changes | hidden | hidden |
| Tester | names and versions only | changes | sees |

Nobody sets a check command; OpenFactory builds them.

### Where the checks come from

`openfactory.yaml` names the apps. For each one, the closest project file at or above its path says
which language builds it, and OpenFactory runs that language's commands
(`src/backend/openfactory/languages/`):

| Language | Recognized by | Checks | Tests |
| --- | --- | --- | --- |
| Python | `pyproject.toml` | ruff, mypy, pyright, if declared | pytest |
| Go | `go.mod` | `go vet`; staticcheck, golangci-lint, if a `tool` in `go.mod` | `go test`, through gotestsum |
| JavaScript, TypeScript | `package.json` | the scripts `lint` and `typecheck`, else ESLint, Biome, `tsc`, if declared | Vitest, Jest, else the script `test` |
| Rust | `Cargo.toml` | clippy | cargo-nextest, documentation tests |
| Java, Kotlin | `pom.xml`, `build.gradle(.kts)` | compilation; Gradle's `check` without the tests | `mvn verify`, `gradle test` |
| .NET | solution or project file | build | `dotnet test` |
| C, C++ | `CMakeLists.txt` | build; clang-tidy, if configured | CTest |
| ROS 2 | `package.xml` | `colcon build` | `colcon test` |

Nothing is stored or configured: the commands are read from the commit that is checked. An app in no
known language is not checked, and the run says so. See
[ADR 0044](adr/0044-the-factory-knows-languages.md).

## The agent container

```bash
docker run --rm --init \
  --label openfactory.managed=true --label openfactory.run=<run> \
  --network openfactory-agent \                    # no route to the internet
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  --tmpfs /home/agent:rw,noexec,nosuid,size=256m \
  --volume <agents>/<run>/<agent>/view:/workspace \
  --volume <agents>/<run>/<agent>/config:/factory:ro \
  --volume <agents>/<run>/<agent>/out:/out \       # the message it hands in
  --volume openfactory-account-<name>:/account \   # the program's own login
  --user 1000:1000 --cap-drop ALL --security-opt no-new-privileges:true \
  --pids-limit 256 --memory 2g --memory-swap 2g --cpus 2 \
  --env HTTPS_PROXY=http://backend:3128 \          # the only way out
  <image> <the program's command line>
```

The image is minimal: no shell, no Node, no Python. `HTTPS_PROXY` leads to the backend's host
filter (`egress.py`). It tunnels TLS to the hosts the adapters list and refuses everything else.
It cannot read the traffic.

Gate containers use the same shape with `openfactory.role=gate`, the project's tools image, the
`openfactory-gate` network with internet access, roomier limits, an executable `/tmp`, and
the check wrapped in `mise exec`. They hold no login. Each gate round has its own `docker:dind` container.

Bind sources must be **host** paths. When the backend runs in a container,
`OPENFACTORY_HOST_WORKSPACES_DIR` and `OPENFACTORY_HOST_AGENTS_DIR` translate them.
