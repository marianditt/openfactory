# OpenCode integration

How OpenFactory drives headless OpenCode inside a sandbox, and how each agent talks back.

Based on OpenCode **V2** docs (`opencode.ai/docs`). Verify against
<https://opencode.ai/docs/> when upgrading.

## The five roles

OpenFactory runs five agents. Four form the relay of the **implement** workflow; one
drives the **plan** workflow. Each role rides its own OpenCode agent definition, its
own gateway model alias, its own view of the workspace, and its own persistent session
per run — no agent ever continues another agent's conversation.

| Role | OpenCode agent | Model alias | Writes | Result protocol |
| --- | --- | --- | --- | --- |
| drafter | `factory-drafter` | `factory/drafter` | nothing (read-only) | `implementation_plan` |
| tester | `factory-tester` | `factory/tester` | declared test paths only | `changed_files` |
| implementer | `factory-implementer` | `factory/coder` | anything except declared test paths | `changed_files` |
| reviewer | `factory-reviewer` | `factory/reviewer` | nothing (read-only) | `approved` + per-role `feedback` |
| planner | `factory-planner` | `factory/planner` | nothing (read-only) | `goal_title`/`plan`/`items` |

The implementer keeps the historical `coder` alias; every other agent rides its own
name. Which role runs on a given send is the send command's `--agent` flag — one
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
  --model factory/coder \         # the role's stable gateway alias
  "<prompt>"
```

`--format json` gives NDJSON we can persist as logs. We parse the final answer for a sentinel
(see below), not from the NDJSON shape, so this stays robust across minor output changes.

## Injected bundle

Per job, written into the cloned workspace before the container starts:

```
opencode.json
AGENTS.md
.opencode/agents/factory-implementer.md
.opencode/agents/factory-drafter.md
.opencode/agents/factory-tester.md
.opencode/agents/factory-reviewer.md
.opencode/agents/factory-planner.md
.opencode/skills/openfactory/SKILL.md       # the selected role's built-in skill
.opencode/plugins/workspace-fs/index.ts     # implementer/tester only
.opencode/workspace-fs.scope.json           # implementer/tester only
```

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
specific: identity and always-rules first, the role's view and round policies next,
the exact `OPENFACTORY_RESULT:` shapes last. Concretely:

- **Identity and boundaries** — who the agent is inside OpenFactory, what the
  automation owns around it (commits, pushes, PRs, and the checks; relaying questions;
  filing the issues), the sandbox's deliberate limits, the factory-managed files it
  must never touch, and the standard for its own output: professional, concise,
  relevant only.
- **Role views** — the implementer learns the tests are the tester's: every declared
  test path is outside its view, never to be read, written, or named. The tester
  learns the reverse: it writes only at the declared test paths, and the source is
  deliberately absent from its view. The drafter, reviewer, and planner read the full
  repository and never write.
- **Round policies** — the implementer never runs checks itself (results arrive as a
  `<check_report>` already reduced to its view); a `<rebase_conflict>` round is
  autonomous and file-editing only. Every relay agent asks at most one question per
  round, and only when a single answer genuinely unblocks it. The reviewer judges
  against the **authoritative prompt** — the original task or issue — with the
  drafter's plan as context only, subordinate to it; a plan that misses the prompt is
  a defect to name for the drafter. The planner's interview and item-balance rules are
  unchanged from before.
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

The drafter, reviewer, and planner receive no plugin at all, and their config
denies the tool explicitly. This tool is only written into factory-run workspaces.
It is not an operator config tool and is irrelevant to the session driving the
factory.

### `opencode.json` (shape)

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "factory/coder",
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
        "coder":    { "modelID": "coder",    "name": "Factory Coder" },
        "planner":  { "modelID": "planner",  "name": "Factory Planner" },
        "drafter":  { "modelID": "drafter",  "name": "Factory Drafter" },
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
model: factory/coder
---

You are the OpenFactory implementer: turn the assigned task into a
focused change inside this workspace. Implement the drafter's plan
in the source it belongs to — the tests are the tester's, and every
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

- `factory-drafter` — "Drafts a task or issue into a structured implementation
  plan." You do not write code, tests, or any file.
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
# drafter — the structured implementation plan
OPENFACTORY_RESULT: {"status":"done","summary":"…","implementation_plan":{
  "goal":"…",
  "interfaces":[{"signature":"…","contract":"…","location":"…"}],
  "acceptance_criteria":["…"], "steps":["…"], "known_bugs":["…"],
  "pseudo_code":"optional — omit the field when there is nothing to sketch"}}

# tester — the test files it created, updated, or deleted
OPENFACTORY_RESULT: {"status":"done","summary":"…","changed_files":["<declared test path>"]}

# implementer — the source files it changed
OPENFACTORY_RESULT: {"status":"done","summary":"…","changed_files":["<path>"]}

# reviewer — the binary verdict; a rejection carries one actionable
# section per relay agent, or the explicit "none"
OPENFACTORY_RESULT: {"status":"done","approved":true}
OPENFACTORY_RESULT: {"status":"done","approved":false,"feedback":{"drafter":"…","tester":"…","implementer":"…"}}
```

- The drafter's plan is validated whole: `goal`, `interfaces` (each with
  `signature`, behavioral `contract`, and `location`), at least one
  `acceptance_criterion`, the ordered `steps`, `known_bugs` (possibly empty), and
  optional, guidance-only `pseudo_code`. An unshaped plan fails the run loudly —
  a plan that silently drops a step is worse than a run that stops.
- The tester's `changed_files` must all match the manifest's declared test
  globs; anything else fails the round by name. The implementer's must all sit
  inside its view.
- The reviewer's rejection needs all three sections (`drafter`, `tester`,
  `implementer`); each is one actionable instruction for that agent or the
  explicit word `none`, and a rejection whose every section is `none` — or a
  verdict without its shape — fails the run instead of looping without content.
  The relay re-enters only the agents with actionable sections, in fixed order:
  an agent runs when its own section or any earlier one is actionable.

The planner's shape is the structured plan proposal — `goal_title`, `plan`, and
`items` (a `title` and a `contribution` each) — which become one filed issue per
item with a GitHub-safe grouping label derived from the goal title.

The driver parses the **last** occurrence of `OPENFACTORY_RESULT:` (falling back to the last fenced
JSON block). Malformed output degrades gracefully: the implementer treats the whole reply as a summary.

The graph maps `status=question` from any agent into a LangGraph `interrupt()`. On
resume the answer is passed back into the **asking agent's own session** — the
`clarify` node routes on the role tag the interrupt carries, so the answer joins
that agent's conversation and no other agent ever sees it. This keeps OpenCode
one-shot per send while still supporting human-in-the-loop through the cockpit.

## Persistent sessions

Each run owns **one OpenCode session per role that runs in it**, living on disk, not
in memory: `data/agents/<run>/<agent>/`. The graph state carries only a small
role-keyed handle — `{instance_id, session_id, attempts, agent}` — so restarts,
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

A failed gate loops back to the **drafter**, not the implementer: the relay re-runs
drafter → tester → code and amends the single run commit, re-rebases and re-runs both gates.
Every check runs (no early exit); failures are aggregated into a short report that is
**reduced to the implementer's view** — the failing check names and at most the non-test
source paths and lines they flag, fail closed — and folded into the drafter's relay section so
the plan can be revised. Raw output, test paths, and test names never cross the barrier; the
unsanitized report stays with the human and the event stream.

Gate failures and reviewer rejections share one failed-round counter. After
`OPENFACTORY_ESCALATION_THRESHOLD` failed rounds (default 3) the `escalation` node pauses on a
`graph_decision` interrupt whose payload names the failing loop's `origin` — `checks`, `tests`,
or `reviewer` — and offers **Continue** (resetting the count; a gate origin synthesizes
drafter-led relay feedback from the already-sanitized report, a reviewer origin reuses the
reviewer's own sections) or **Cancel** (which ends the run as `cancelled`). Rebase conflicts go
straight back to the agent and never count toward escalation.

Where the checks come from (merged by name, human input first):

1. `OPENFACTORY_STATIC_CHECK_COMMAND` — the simple single-command input.
2. `checks:` in `openfactory.yaml` (or `OPENFACTORY_CHECKS`) — named entries with a stage, for
   multi-language repos.
3. Opt-in per-repo discovery (`OPENFACTORY_CHECKS_AUTO=1`): ruff config → `ruff check .` and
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
    --agent factory-implementer --model factory/coder "<prompt>"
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
(`coder`, `planner`, `drafter`, `tester`, `reviewer`) and the `switch/*`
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
