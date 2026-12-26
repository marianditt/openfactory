# OpenCode integration

How OpenFactory drives headless OpenCode inside a sandbox, and how each agent talks back.

Every round's information travels as files — the **run dossier** under
`.openfactory/run/` in the workspace (ADR 0033): the shared `prompt.md`, a
per-role `view.md`, a per-role `memory.md`, and one `NNNN-inbox.md` /
`NNNN-outbox.md` pair per round. The argv prompt is constant boilerplate
that names the inbox file, so no payload can ever hit the exec argument
limit; the `OPENFACTORY_RESULT:` line remains the decision protocol.

Based on OpenCode **V2** docs (`opencode.ai/docs`). Verify against
<https://opencode.ai/docs/> when upgrading.

## The five roles

OpenFactory runs five agents. Four form the relay of the **implement** workflow; one
drives the **plan** workflow. Each role rides its own OpenCode agent definition, its
own gateway model alias, its own view of the workspace, and its own persistent session
per run — no agent ever continues another agent's conversation.

| Role | OpenCode agent | Model alias | Writes | Result protocol |
| --- | --- | --- | --- | --- |
| orchestrator | `factory-orchestrator` | `factory/orchestrator` | nothing (read-only) | `delegate` (`role` + `brief`, or `commit` + the structured `CommitDecision`) |
| tester | `factory-tester` | `factory/tester` | declared test paths only | `changed_files` |
| implementer | `factory-implementer` | `factory/implementer` | anything except declared test paths | `changed_files` |
| reviewer | `factory-reviewer` | `factory/reviewer` | nothing (read-only) | `approved` + per-role `feedback` |
| planner | `factory-planner` | `factory/planner` | nothing (read-only) | `goal_title`/`plan`/`items` |

Every agent rides its own-name alias, so the roster and the gateway share one
vocabulary. Which role runs on a given send is the send command's `--agent` flag — one
workspace serves one run, and the relay's rounds rotate through the roles.

## Install & run

- The agent image is deliberately minimal: a distroless base with the pinned
  OpenCode native binary (installed via `npm install -g @opencode/cli` in a
  fetch stage — the npm postinstall selects the platform binary), a
  statically linked ripgrep, and CA certificates. No shell, no node, no
  Python: OpenCode's read/write/glob/grep tools are the agent's whole
  interface, and the injected permissions deny `shell` outright.
- Headless command (one-shot, machine-readable):

```bash
opencode run \
  --standalone \        # private server, no shared background service
  --archived \          # keep scripted sessions out of inbox/session lists
  --auto \              # auto-approve remaining `ask` rules (denies still win)
  --format json \       # newline-delimited JSON events
  --session <id> \      # continue this session, or create it on first use
  --agent factory-implementer \   # any of the five factory-* agents
  --model factory/implementer \  # the role's stable gateway alias
  "<frame>"             # constant: names the round's inbox file (ADR 0033)
```

`--format json` gives NDJSON we can persist as logs. We parse the final answer for a sentinel
(see below), not from the NDJSON shape, so this stays robust across minor output changes.

## Injected bundle

Per job, written into the cloned workspace before the container starts:

```
opencode.json
AGENTS.md
.opencode/agents/factory-implementer.md
.opencode/agents/factory-orchestrator.md
.opencode/agents/factory-tester.md
.opencode/agents/factory-reviewer.md
.opencode/agents/factory-planner.md
.opencode/skills/openfactory/SKILL.md       # the selected role's built-in skill
.opencode/plugins/workspace-fs/index.ts     # implementer/tester only
.opencode/workspace-fs.scope.json           # implementer/tester only
.openfactory/run/                           # the run dossier (ADR 0033)
  prompt.md                                 # the original prompt — every role
  orchestrator/peers/{README,tester,implementer}.md   # hub only
  <role>/view.md                            # role-projected listing, per send
  <role>/memory.md                          # agent-written, per run
  <role>/frames/NNNN-inbox.md               # written before the send
  <role>/frames/NNNN-outbox.md              # written after, from the result
```

The dossier is rewritten per send for the acting role only (the frame
files accumulate as the run's immutable record), is read-denied per
foreign role in `opencode.json`, and never reaches git: `.openfactory/`
rides the repository exclude and `is_factory_path` keeps it out of the
changed-files derivation.

One workspace serves one run, so the bundle's `default_agent` and skill are tailored
to the role that is about to run (the send command also passes `--agent` explicitly);
every agent definition ships in every workspace, and the flag selects which one runs.
`AGENTS.md` is agent-agnostic on purpose: it is the same route to the skill for every
role.

### Skills

The skill is the selected role's complete contract, and it is **factory-owned and
immutable**: it is a constant in the factory's source (`opencode/bundle.py`), injected
verbatim into the run's workspace. There is no operator-editable file behind it — `up`
seeds nothing, the factory never reads a skill from disk, and no operator-writable
artifact exists anywhere. The cockpit's agent settings page displays each skill
read-only (a `<details>` block fed by `GET /api/agents`), next to the per-agent model
picker; the only operator decision per agent is its model.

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
  the reviewer is a black box in both directions and its contract never crosses out.
- **Role views** — the implementer learns the tests are the tester's: every declared
  test path is outside its view, never to be read or written (naming one as a
  pointer is fine). The tester
  learns the reverse: it writes only at the declared test paths, and the source is
  deliberately absent from its view. The orchestrator, reviewer, and planner read the
  full repository — every role's listing is recomputed from
  the live workspace on every round, so they see every change — and the read-only
  roles have no
  mutating tool at all: every `edit` is denied but their own memory file, no `shell`
  is ever granted, and the bulk filesystem tool is not injected for them.
- **Round policies** — the orchestrator is the read-only hub every round flows
  through: its inbox receives the raw task/issue text, gate reports, reviewer feedback,
  rebase conflicts, and each delegate's report-back (role, summary, derived changed
  paths) — never another role's session —
  then routes one of three ways: a delegate round for `tester` or `implementer` with a
  per-role brief, or `commit` — the relay's completion signal, carrying the commit
  message, the version impact, and the merge request's title and description. Both
  delegates work only from that brief (never raw reports, never another delegate's
  result), always report back to the hub, and ask at most one
  question per round — only when the answer would change what they do.
  Questions are unlimited across rounds — asking ends the round and the
  answer begins the next — so no agent rations its questions, and no
  agent ever forces a solution to something it cannot solve. A rebase-conflict
  round is delegated by the orchestrator; the human is asked only when the delegation
  is unclear, and committing is not an option while the conflict is unresolved — a
  decision that ignores that escalates to the human instead of executing. The
  reviewer judges against the **authoritative prompt** alone — the
  original task or issue, beside the run's diff in its inbox. The planner's interview
  and item-balance rules are unchanged from before.
- **The result protocol** — the exact JSON lines for that role (see below).

The always-visible files around the skill only route to it — they never restate it:
the agent definitions name the roles and mandate reading the skill; `AGENTS.md`
points at the same skill. The agent meets every fact exactly once.

### Workspace-scoped bulk filesystem tool

Implementer and tester bundles add a local OpenCode plugin at
`.opencode/plugins/workspace-fs/index.ts`. OpenCode discovers it from the generated
workspace; the distroless agent image needs no Node, shell, or additional runtime.
It registers exactly one tool, `workspace_bulk_fs` (the `bulk_fs` tool in the
`workspace` namespace), with no commands, MCP servers, network calls, or
shell/exec path.

The tool accepts `operation` (`move`, `copy`, `delete`, `rename`), `selectors`
(glob including `**/*.*`, regex, or literal), an optional `selector_kind`, and a
`destination` for mutating operations. It:

- derives its root from the plugin's own OpenCode location — the workspace that
  this factory run checked out — so it works in a job checkout and in dogfooding;
- accepts only relative paths, rejecting absolute paths, `..`, and all symlinks
  (one resolving outside the workspace is reported as an escape); factory-managed
  paths (`.git/**`, `.opencode/**`, `opencode.json*`, `AGENTS.md`,
  `.openfactory/**`) are always denied;
- validates the **entire** batch (sources, destinations, collisions, policy) and
  then applies it with rollback, so an invalid selector, missing file, escape, or
  failed mutation leaves no partial changes and returns an informative reason;
- enforces the role policy generated at `.opencode/workspace-fs.scope.json`. The
  manifest-driven views hand down exact allow/deny globs through `write_bundle`'s
  `workspace_tool_scope`: the tester's scope allows only the declared test paths;
  the implementer's allows everything except them. An empty allow list is
  meaningful — a repo that declares no tests hands the tester nothing to touch —
  and protected factory paths stay denied even if an override tried to allow
  them.

The orchestrator, reviewer, and planner receive no plugin at all, and their config
denies the tool explicitly. This tool is only written into factory-run workspaces.
It is not an operator config tool and is irrelevant to the session driving the
factory.

### `opencode.json` (shape)

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "factory/implementer",
  "default_agent": "factory-implementer",   // the role this workspace runs
  "update": "disable",
  "permissions": [
    { "action": "*", "resource": "*", "effect": "allow" },
    { "action": "external_directory", "resource": "*", "effect": "deny" },
    { "action": "read", "resource": ".git/**", "effect": "deny" },
    { "action": "edit", "resource": ".git/**", "effect": "deny" },
    { "action": "edit", "resource": ".opencode/**", "effect": "deny" },
    { "action": "edit", "resource": "opencode.json", "effect": "deny" },
    { "action": "edit", "resource": "opencode.jsonc", "effect": "deny" },
    { "action": "webfetch", "resource": "*", "effect": "deny" },
    { "action": "websearch", "resource": "*", "effect": "deny" },
    { "action": "shell", "resource": "*", "effect": "deny" },
    { "action": "shell", "resource": "git push *", "effect": "deny" },
    { "action": "shell", "resource": "sudo *", "effect": "deny" }
    // …plus, for the narrow views, a read *and* edit deny per declared
    // test glob (implementer) or per non-test path (tester), and denies
    // on the files that carry those bounds: the manifest, the scope
    // file, and this config itself.
  ],
  "providers": {
    "factory": {
      "name": "OpenFactory Gateway",
      "env": ["OPENFACTORY_LLM_KEY"],
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://backend:8000/gateway/v1",
        "apiKey": "{env:OPENFACTORY_LLM_KEY}"
      },
      "models": {
        "implementer": { "modelID": "implementer", "name": "Factory Implementer" },
        "planner":  { "modelID": "planner",  "name": "Factory Planner" },
        "orchestrator": { "modelID": "orchestrator", "name": "Factory Orchestrator" },
        "tester":   { "modelID": "tester",   "name": "Factory Tester" },
        "reviewer": { "modelID": "reviewer", "name": "Factory Reviewer" }
      }
    }
  }
}
```

Notes:
- We use a **custom OpenAI-compatible provider** pointing at the backend's gateway
  proxy. It is stable, explicit, and routes all traffic through the backend, which
  is the only place the provider credential exists.
- Every role's alias is present; each `modelID` binds to the connector default or
  to `switch/<model>` when the operator switched that agent's model at runtime.
  OpenCode keeps sending `factory/<alias>`; only the binding changes.
- `permissions` is ordered; the **last matching rule wins**, so broad `allow` comes first and
  specific `deny` rules follow. The blanket `shell` deny holds even under `--auto`, which never
  overrides a configured deny: the agent never runs commands — the gate owns checks, the backend
  owns git, and the minimal agent image contains no shell anyway.
- The role-view denies are generated from the same manifest globs as everything
  else, with brace alternations expanded so no matcher widens them. The files that
  name those bounds — the layout manifest, the bulk tool's scope file, this config
  — are unreadable to the narrow views alongside them: the bounds are policy, not
  content, and a single read would hand the role the very paths it must not see.
- Default OpenCode policy allows `external_directory` access; we must deny it explicitly.
- The container network is the real egress boundary (the agent network is internal — no internet
  route); permissions are defense in depth. ripgrep ships in the image, so OpenCode's grep tool
  never needs its on-demand download.

### Agent files

`.opencode/agents/factory-implementer.md`:

```markdown
---
description: Implements a coding task inside the workspace.
mode: primary
model: factory/implementer
---

You are the OpenFactory implementer: turn the assigned task into a
focused change inside this workspace. Implement the orchestrator's
brief in the source it belongs to — the tests are the tester's, and every
declared test path is outside your view.
`.opencode/skills/openfactory/SKILL.md` is your contract for every
round of this run — read it before your first action and follow it
through the final `OPENFACTORY_RESULT:` line it defines.
For bulk file moves, copies, renames, and deletes, use the injected
`workspace_bulk_fs` tool; it is workspace-scoped and fails the
whole batch atomically on any bad path.
```

The other four definitions share the front-matter shape, each with its own
description, `model: factory/<alias>`, and a body that names the role and routes
to the same skill:

- `factory-orchestrator` — "Routes tasks and reports to the tester or the
  implementer, and decides the commit." You do not write code, tests, or any file.
- `factory-tester` — "Writes tests that falsify a buggy implementation." Only at
  the declared test paths; bulk moves through the injected tool, scoped to those
  paths.
- `factory-reviewer` — "Judges a change production-ready before it is
  published." You never modify anything.
- `factory-planner` — "Refines a feature idea into a plan of issues." You do not
  write code.

No definition carries a policy or a protocol shape: the skill is the single
source, and the definitions only name roles and route to it. `AGENTS.md`
is the same route, workspace-level and agent-agnostic.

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

# reviewer — the binary verdict; a rejection carries one actionable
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
- The reviewer's rejection needs both sections (`tester`, `implementer`); each is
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

For a structured role (orchestrator, reviewer), a done result that still fails its contract
gets **one correction round in that role's own session**: the exact violation and the closed
set of valid options are delivered as a **protocol-correction section of the next round's
inbox** — factory voice, never the human's reply section — keeping the round's
original input and conversation intact. No degraded decision is ever substituted. If the
second round also fails, the run escalates with origin `protocol_breach` — uncounted and
surgical on Continue, which returns to the role that breached with the human's optional
note rather than failing the run.

The graph maps `status=question` from any agent into a LangGraph `interrupt()`. On
resume the answer is passed back into the **asking agent's own session** — the
`clarify` node routes on the role tag the interrupt carries, so the answer joins the
next round's inbox as its "The human's reply" section and
that agent's conversation alone. This keeps OpenCode
one-shot per send while still supporting human-in-the-loop through the cockpit.

## Persistent sessions

Each run owns **one OpenCode session per role that runs in it**, living on disk, not
in memory: `data/agents/<run>/<agent>/`. The graph state carries only a small
role-keyed handle — `{instance_id, session_id, agent}` — so restarts,
interrupts, and idle waits are harmless, and no handle can ever route one agent's
conversation into another's session:

- **open** — the backend creates `data/agents/<run>/<agent>/`, mints a per-instance
  gateway token (`OPENFACTORY_AGENT_KEY_TTL`, default `24h`), and returns the handle.
  When the directory already exists (backend restart, resumed run) it **reattaches**
  instead.
- **send** — every message (initial task, clarification answer, or check report) runs a fresh
  `docker run --rm` container that continues that role's session:

  ```bash
  opencode run --standalone --archived --auto --format json \
    --session <session-id> "<message>"
  ```

  `--session` continues the id or creates it on the first send, so the backend can mint the id
  upfront. Session state persists because the per-role directory's `session/` subtree is
  mounted at `/opencode-session` with `XDG_DATA_HOME=/opencode-session` (OpenCode stores
  under `<data home>/opencode`). The mount is a top-level path, **not**
  `~/.local/share/opencode`: Docker pre-creates bind-mount targets as root, which
  would leave `~/.local` root-owned inside the container and break OpenCode's own
  `~/.local/state` writes with `EACCES`. Nothing else about the container survives.
- **close** — revokes the token and deletes the role's directory. The graph's final
  node closes every role the run opened on success; the runner closes them on
  failure or cancellation; a **startup reconciler** closes anything left behind
  (keeping sessions of runs that can still resume) and force-removes stray
  containers by their `openfactory.managed` label.

The per-instance key is stored in `meta.json` — which also names the agent — **next
to** (never inside) the mounted session directory, mode `0600`. A key that expires
while the run waits on a human interrupt is re-minted transparently on the next
send; a rejected key is retried once with a fresh one. Rate-limited sends (`429`)
surface as a structured result and are retried with backoff
(`OPENFACTORY_AGENT_RATE_LIMIT_RETRIES`, `…_BACKOFF`) before the run fails.

## The checks gate

After the run's single commit is rebased onto the latest base, the graph runs the configured
**static checks** in a gate container — the toolchain image (`openfactory-gate`) with the workspace
mounted, but no model key and no session mount. Commands run with `bash -lc`; the image must contain
the toolchain (it ships `ruff`-ready Python, `pytest`, `uv`, `git`, `ripgrep`, Node/`pnpm`, Go, and
the Docker CLI with the compose plugin). Every gate round also gets a throwaway privileged
`docker:dind` sidecar, so e2e suites can build images and run containers via
`DOCKER_HOST` without the gate ever touching the host daemon.

- **precommit** (`checks` phase) runs on the rebased commit — lint, format, typecheck.
- **prepush** (`tests` phase) runs after `checks` on the same commit — heavyweight suites.

The toolchain (language runtimes, package managers, build tools) must ship in the checks
image: setup and each check run in separate containers sharing only the staged workspace
copy, with no writable place to install a tool into the image. An optional per-repo
`setup_command` installs dependencies once into that copy before the checks, so its
installed files are visible to this round's checks and discarded with the copy afterwards.

A failed gate loops back to `orchestrator`: the raw report reaches only the orchestrator,
the human's decision, and the event stream. The orchestrator relays a fresh brief to the
delegate that should fix it, and the rounds amend the single run commit, re-rebase and
re-run both gates. Every check runs (no early exit); failures are aggregated into a short
report for the human's escalation decision. Raw output and file content never
reach a delegate — only the orchestrator's brief does, and it may name paths as
pointers.

Failed gates, reviewer rejections, and stopped rebases all spend one attempt on the shared
`OPENFACTORY_ATTEMPTS` counter (default 5); a clarifying question never does. When the bound
is reached, the `escalation` node pauses on an `escalation` interrupt whose payload names
the failing loop's `origin` — `checks`, `tests`, `reviewer`, `conflicts`, `delegates`,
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
returns to that role (`orchestrator` or `reviewer`) with the human's note.

Where the checks come from (the repository's saved config first, by name):

1. The repository's saved checks (edited or discovered in the cockpit).
2. `checks:` in `openfactory.yaml` (or `OPENFACTORY_CHECKS`) — named entries with a stage, for
   multi-language repos; with no saved repository config these are the whole gate.
3. Per-repo discovery through the same cockpit: ruff config → `ruff check .` and
   `ruff format --check .`; `Makefile` `lint:`/`test:` targets; `package.json` `lint`/`typecheck`
   scripts; a `tests/` directory → `python3 -m pytest -q` (prepush).

Nothing configured — the default — means no checks are executed.

## Sandbox invocation

The backend launches a sibling container via the Docker socket:

```bash
docker run --rm --init \
  --name openfactory-job-<run>-s<n> \
  --label openfactory.managed=true \
  --label openfactory.run=<run> \
  --label openfactory.role=agent \
  --network openfactory-agent \        # internal: no internet route; backend + agent only
  --add-host host.docker.internal:host-gateway \  # lets a host-run backend serve the sandbox
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  --tmpfs /run:rw,noexec,nosuid,size=64m \
  --tmpfs /home/agent:rw,noexec,nosuid,size=256m \
  --volume <host-workspace>:/workspace \  # work tree only: git metadata stays outside the mount
  --volume <host-agents-dir>/<run>/<agent>/session:/opencode-session \
  --workdir /workspace \
  --user 1000:1000 \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --ipc private \
  --pids-limit 256 --memory 2g --memory-swap 2g --cpus 2 \
  --ulimit nofile=1024:2048 \
  --env HOME=/home/agent \
  --env XDG_DATA_HOME=/opencode-session \  # where OpenCode keeps the session store
  --env OPENFACTORY_LLM_KEY \           # forwards the backend's per-instance token, value not in argv
  openfactory-agent:dev \
  opencode run --standalone --archived --auto --format json \
    --session <session-id> \
    --agent factory-implementer --model factory/implementer "<prompt>"
```

Gate containers use the same shape with `--label openfactory.role=gate`, no key,
`--network openfactory-gate` (egress-enabled), roomier limits
(`--memory 4g --pids-limit 512`), an exec-capable `/tmp`
(`--tmpfs /tmp:rw,exec,nosuid,size=512m` — `go test` executes the binaries it
links there; Docker mounts tmpfs `noexec` unless `exec` is spelled out), and
`bash -lc <check-command>` plus `--env DOCKER_HOST=tcp://<dind-sidecar>:2375`
instead of OpenCode. The sidecar: one `docker run -d --privileged docker:dind`
per gate round, labeled with the run id, its `/var/lib/docker` on a per-round
directory beside the staged workspace copy — nothing survives the round.

The backend issues a per-instance gateway token scoped to every agent alias
(`implementer`, `planner`, `orchestrator`, `tester`, `reviewer`) and the `switch/*`
namespace when the session opens
and revokes it on close. The sandbox never sees the provider credential — the token is
only useful against the backend's own proxy, which swaps in the real key server-side
(unless per-run tokens are explicitly disabled, in which case one shared token serves
the same boundary).

The workspace bind source must be the **host** path; when the backend itself runs in a container,
`OPENFACTORY_HOST_WORKSPACES_DIR` bridges container path → host path, and
`OPENFACTORY_HOST_AGENTS_DIR` does the same for the per-role session directories.

Only the work tree is mounted. The run's git metadata lives in a separate git dir
(`OPENFACTORY_GIT_DIRS_DIR`, default `.openfactory/data/gitdirs/<run>.git`) that the sandbox never
sees, and the workspace contains no `.git` at all — a compromised agent cannot rewrite config or
hooks that the backend would later execute. The backend addresses the repo explicitly
(`git --git-dir … --work-tree …`) for clone/commit/diff/push.

## Why not `opencode serve` yet?

`opencode serve` + the HTTP API would let us answer native permission/question prompts live and
stream structured events. That is richer but heavier. OpenFactory uses one-shot `run` per send,
with each role's session persisted on disk so every send continues the same conversation, and
graph-mediated questions (`docs/architecture.md#6-human-in-the-loop-protocol`). We keep the
`AgentRunner` interface so a server-backed runner can replace the CLI runner later.
