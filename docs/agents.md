# How agents run

Every agent runs headless in a container, with one of the programs described in
[AI accounts](ai-accounts.md). This page describes what is the same for all of them.

Every round's information travels as files, the **run dossier** under `.openfactory/run/`
(ADR 0033). The command line carries a constant prompt that names the round's inbox file. The
`OPENFACTORY_RESULT:` line is the decision protocol.

## The five roles

Four agents form the relay of the **implement** workflow; one drives the **plan** workflow. Each
has its own skill, models, view of the workspace, and conversation per run.

| Role | Writes | Result |
| --- | --- | --- |
| orchestrator | nothing (read-only) | `delegate` (`role` + `brief`, or `commit` + the structured `CommitDecision`) |
| tester | declared test paths only | `summary` |
| implementer | anything except declared test paths | `summary` |
| implementation reviewer | nothing (read-only) | `approved` + per-role `feedback` |
| planner | nothing (read-only) | `goal_title`/`plan`/`items` |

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
  prompt.md                           # the original task, for every role
  orchestrator/peers/{README,tester,implementer}.md   # hub only
  <role>/view.md                      # the role's file listing, per round
  <role>/memory.md                    # written by the agent, per run
  <role>/frames/NNNN-inbox.md         # written before the round
  <role>/frames/NNNN-outbox.md        # written after it, from the result
```

A view receives only `prompt.md` and the acting role's own directory, and only `memory.md` is
taken back. The dossier never reaches git.

A repository's own agent instructions, settings, hooks, and tool servers (`AGENTS.md`,
`CLAUDE.md`, `.claude/`, `.opencode/`, `.mcp.json`, and the like) are neither loaded nor shown to
agents, and a commit never changes them.

## Tools

Agents read, list, and search files. The implementer and the tester also edit files. Nobody has a
shell or web access. The rules are allow-lists, so a tool added by a new version of a program
stays unavailable. They are defense in depth: what a role must not see is absent from its
container.

Three roles have one factory tool each. Both tools come from a small MCP server
(`src/agent-tools/`) in the agent image, the same for every program.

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
the exact `OPENFACTORY_RESULT:` shapes last. Concretely:

- **Identity and boundaries** — who the agent is inside OpenFactory, what the
  automation owns around it (commits, pushes, PRs, and the checks; relaying questions;
  filing the issues), the sandbox's deliberate limits, the factory-managed files it
  must never touch, and the standard for its own output: professional, concise,
  relevant only.
- **The dossier (ADR 0033)** — "Your files": where the round arrives (the inbox file
  the frame names), where the original prompt lives (`prompt.md` — every role's
  context; a delegate's instruction is always its brief), the recomputed `view.md`,
  the immutable frames as the look-back record, and the **memory protocol**: one
  `memory.md` per role, per run, fully replaced every round — keep what matters,
  drop what doesn't, correct what was wrong — strictly private, the only file the
  agent may write, rebuildable from the previous outbox, and always outranked by the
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
  rebase conflicts, and each delegate's report-back (role, summary, derived changed
  paths) — never another role's session —
  then routes one of three ways: a delegate round for `tester` or `implementer` with a
  per-role brief, or `commit` — the relay's completion signal, carrying the commit
  message, the version impact, and the merge request's title and description. Both
  delegates work only from that brief (never raw reports, never another delegate's
  result) and always report back to the hub. Every role asks at most one
  question per round, only when the answer would change what it does, and never
  forces a solution to something it cannot solve. **The delegates ask the
  orchestrator, never the human**: it knows the code and answers with the asker's
  next brief (ADR 0045). To make most questions unnecessary, its briefs give both delegates the same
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
- **The result protocol** — the exact JSON lines for that role (see below).

The prompt of every round only names the skill and the inbox file, so an agent meets every
fact exactly once.

## Result protocol

Headless agents cannot block on interactive `question`/permission prompts, so OpenFactory defines a
sentinel the agent must emit as its **final line**. Each role has its own `done`
shape; the question shape is shared:

```text
OPENFACTORY_RESULT: {"status":"question","question":"…"}
```

The relay's shapes:

```text
# orchestrator — a delegate round and its complete brief…
OPENFACTORY_RESULT: {"status":"done","summary":"…","delegate":{
  "role":"tester"|"implementer","brief":"<the full instruction for that role>"}}

# …or the relay's completion signal, carrying the commit instruction
OPENFACTORY_RESULT: {"status":"done","summary":"…","delegate":{"role":"commit","commit":{
  "message":"<the commit message>","version":"patch"|"minor"|"major",
  "mr_title":"<the merge request title>","mr_description":"<the merge request description>"}}}

# tester — the test files it created, updated, or deleted are derived by
# the factory from the workspace; the payload carries the summary alone
OPENFACTORY_RESULT: {"status":"done","summary":"<the round's context for the orchestrator>"}

# implementer — same: the changed files are derived, never reported
OPENFACTORY_RESULT: {"status":"done","summary":"<the round's context for the orchestrator>"}

# implementation reviewer — the binary verdict; a rejection carries one actionable
# section per delegate, or the explicit "none"
OPENFACTORY_RESULT: {"status":"done","approved":true}
OPENFACTORY_RESULT: {"status":"done","approved":false,"feedback":{"tester":"…","implementer":"…"}}
```

- The orchestrator's `delegate` is validated whole: `role` must be `tester`,
  `implementer`, or `commit`; a delegate decision needs a non-empty brief and a commit
  decision needs its complete commit payload (message, version, merge-request title and
  description) — an unshaped decision is never guessed into a routing. A brief may
  name relevant paths (including declared test paths for the implementer or source paths
  for the tester); only file *content* is gated by the role views. A `commit` decision
  while a rebase conflict is unresolved is never executed — it escalates to the human
  instead of committing past the conflict.
- The delegates never report changed files: their `done` payload is the summary alone,
  and the factory derives the round's changed paths from the workspace's before/after
  diff — validated against the acting role's view (the tester's paths must match a
  declared test glob; none of the implementer's may). A derived change outside the
  role's view is never accepted: the round is uncounted and escalates to the human at
  once with origin `view_violation`, rather than failing the run. Accepted paths are
  relayed to the orchestrator beside the summary as the round's `DelegateResult`. The summary is the agent's
  context for the orchestrator and any follow-up round: what changed, what still needs
  attention, what the next delegate should know.
- The implementation reviewer's rejection needs both sections (`tester`, `implementer`); each is
  one actionable instruction for that delegate or the explicit word `none`, and a
  rejection whose every section is `none` — or a verdict without its shape — is
  rejected instead of looping without content. Every valid rejection re-enters
  `orchestrator`, which reads the sections and decides the next routing.

The planner's shape is the structured plan proposal — `goal_title`, `plan`, and
`items` (a `title` and a `contribution` each) — which become one filed issue per
item with a GitHub-safe grouping label derived from the goal title.

The driver parses the **last** occurrence of `OPENFACTORY_RESULT:` (falling back to the last fenced
JSON block). A deeply nested decision whose only flaw is a dropped closing brace is completed
structurally — never by inventing a field or a value — and the parsed line becomes a typed
`AgentResult` whose `done` payload is validated against the role's Pydantic model, the same
contract the graph enforces. Malformed output degrades gracefully only for the plain working
roles: the implementer treats the whole reply as a summary.

For a structured role (orchestrator, implementation reviewer), a done result that still fails its contract
gets **one correction round in that role's own session**: the exact violation and the closed
set of valid options are delivered as a **protocol-correction section of the next round's
inbox** — factory voice, never the human's reply section — keeping the round's
original input and conversation intact. No degraded decision is ever substituted. If the
second round also fails, the run escalates with origin `protocol_breach` — uncounted and
surgical on Continue, which returns to the role that breached with the human's optional
note rather than failing the run.

A question of the tester or the implementer goes to the orchestrator's inbox and stays open
until that delegate has its next brief; a `commit` before that is an invalid decision and gets
the correction round above. A round that ended with a question counts towards the delegate's
round limit.

The graph maps `status=question` from every other agent into a LangGraph `interrupt()`. On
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

A failed gate loops back to `orchestrator`. Its inbox lists every step, how it ended, and the file
with its complete output, under `orchestrator/gates/`; no other role's view contains these files,
and the human finds them on the run's reports page. A test step also leaves its results as JUnit
XML, and the round counts them. The orchestrator relays a fresh brief to the
delegate that should fix it, and the rounds amend the single run commit, re-rebase and
re-run both gates. Every check runs (no early exit), and the
human's escalation decision names the failed ones. Raw output and file content never
reach a delegate — only the orchestrator's brief does. It describes a failed test to the
implementer as behavior, expected and actual, and never names the test.

Implementation reviewer rejections and stopped rebases spend one attempt on the shared
`OPENFACTORY_ATTEMPTS` counter (default 5). A failed gate does too, unless it made progress: fewer
problems than this gate ever had in the run. A question never counts as an attempt. When the bound
is reached, the `escalation` node pauses on an `escalation` interrupt whose payload names
the failing loop's `origin` — `checks`, `tests`, `unavailable`, `implementation_reviewer`, `conflicts`, `delegates`,
`conflict_ignored`, `view_violation`, or `protocol_breach` — and offers
**Continue** (resetting every counter and re-entering `orchestrator` with the same failure
context) or **Cancel** (which ends the run as `cancelled`), optionally beside the human's
free-text note: recorded on the interrupt and delivered to the next round on Continue. Rebase conflicts go to
`orchestrator` like any other failure loop, so they can escalate too. The relay itself is
bounded the same way: more calls to either delegate than the bound without a commit decision
escalates with origin `delegates`. And a `commit` decision that ignores an unresolved
conflict is never executed: the first violation escalates at once with origin
`conflict_ignored`, uncounted — its Continue is surgical, clearing only the violation flag
while the counters keep their counts. A delegate whose real file changes cross its role
view escalates the same way, at once and uncounted, with origin `view_violation`; its
Continue clears only the violation flag with the offending files still in place. A role
that still cannot produce a valid decision after its in-session correction escalates with
origin `protocol_breach`, also uncounted; its Continue clears only the breach flag and
returns to that role (`orchestrator` or `implementation_reviewer`) with the human's note.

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
