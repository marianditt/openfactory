# OpenCode integration

How OpenFactory drives headless OpenCode inside a sandbox, and how the agent talks back.

Based on OpenCode **V2** docs (`opencode.ai/docs`). Verify against
<https://opencode.ai/docs/> when upgrading.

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
  --agent factory-implementer \
  --model factory/coder \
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
.opencode/agents/factory-planner.md
.opencode/skills/openfactory/SKILL.md
.opencode/plugins/workspace-fs/index.ts       # implementer/tester only
.opencode/workspace-fs.scope.json             # implementer/tester only
```

One workspace serves one run of one workflow, so the bundle's `default_agent` and skill
are tailored to the role that is about to run (the send command also passes `--agent`
explicitly). `AGENTS.md` is agent-agnostic on purpose: it is the same route to the
skill for either role.

The skill is **operator-editable**: the backend seeds the factory default to
`<state>/skills/<name>/SKILL.md` on startup and injects that file — falling
back to the built-in default when it is absent. Editing the seeded file
applies on the next run; the factory never overwrites an operator's edit.
`/api/config` exposes each agent's resolved skill so the cockpit settings
page can show it.

The default skills are each agent's complete contract, and the only place a policy or a
protocol shape lives. They are self-contained — nothing in them refers to another
document — and ordered general to specific: identity and always-rules first, the
round-specific policies next, the exact `OPENFACTORY_RESULT:` shapes last. The
description line is minimal and tells the agent to aim for minimal, professional
results. Concretely:

- **Identity and boundaries** — who the agent is inside OpenFactory, what the
  automation owns around it (commits, pushes, PRs, and the checks for the
  implementer; relaying questions and filing the issues for the planner), the
  sandbox's deliberate limits, the factory-managed files it must never touch, and
  the standard for its own output: professional, concise, relevant only.
- **Round policies** — for the implementer: checks are run *for* it, never by it
  (results arrive as a `<check_report>`), and a `<rebase_conflict>` round is
  autonomous and file-editing only. For the planner: the interview asks one
  focused question only where a plan would otherwise rest on an assumption, and
  the plan balances item count against item complexity — few simple items, one
  item per plan step.
- **The result protocol** — the exact JSON lines, including the planner's
  structured plan: `goal_title`, `plan`, and `items` (a `title` and a
  `contribution` each), which become one filed issue per item with a GitHub-safe
  grouping label derived from the goal title.

The always-visible files around the skill only route to it — they never restate it:
the agent definition names the role and mandates reading the skill; `AGENTS.md`
points at the same skill. The agent meets every fact exactly once.

The `agents:` mapping is the per-agent root in settings — one entry per agent
(the implementer and the planner today), ready for the reviewer agent of later
workflows.

### Workspace-scoped bulk filesystem tool

Implementer (and, once registered, tester) bundles add a local OpenCode plugin at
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
- enforces the role policy generated at `.opencode/workspace-fs.scope.json`.
  Today the implementer may edit anywhere in the workspace except protected
  paths; later manifest-driven views pass narrow allow/deny globs (tester: test
  globs only; implementer: no test paths) through `write_bundle`'s
  `workspace_tool_scope` argument. Planner and other read-only roles receive no
  plugin at all, and the config denies the tool explicitly.

This tool is only written into factory-run workspaces. It is not an operator
config tool and is irrelevant to the session driving the factory.

### `opencode.json` (shape)

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "factory/coder",
  "default_agent": "factory-implementer",   // or "factory-planner" for plan runs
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
        "coder":   { "modelID": "coder",   "name": "Factory Coder" },
        "planner": { "modelID": "planner", "name": "Factory Planner" }
      }
    }
  }
}
```

Notes:
- We use a **custom OpenAI-compatible provider** pointing at the backend's gateway
  proxy. It is stable, explicit, and routes all traffic through the backend, which
  is the only place the provider credential exists.
- `permissions` is ordered; the **last matching rule wins**, so broad `allow` comes first and
  specific `deny` rules follow. The blanket `shell` deny holds even under `--auto`, which never
  overrides a configured deny: the agent never runs commands — the gate owns checks, the backend
  owns git, and the minimal agent image contains no shell anyway.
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
focused, well-tested change inside this workspace.
`.opencode/skills/openfactory/SKILL.md` is your contract for every
round of this run — read it before your first action and follow it
through the final `OPENFACTORY_RESULT:` line it defines.
```

`.opencode/agents/factory-planner.md` is the plan workflow's role — same front-matter
shape with `model: factory/planner` — and the same shape of body:

```markdown
---
description: Refines a feature idea into a plan of issues.
mode: primary
model: factory/planner
---

You are the OpenFactory planner: refine the assigned feature idea
into a plan the factory can file as issues. You do not write code.
`.opencode/skills/openfactory/SKILL.md` is your contract for every
round of this run — read it before your first action and follow it
through the final `OPENFACTORY_RESULT:` line it defines.
```

Neither definition carries a policy or a protocol shape: the skill is the single
source, and the definition only names the role and routes to it. `AGENTS.md`
is the same route, workspace-level and agent-agnostic.

### Skills

`.opencode/skills/openfactory/SKILL.md` is the run's one contract: identity and
boundaries, the round policies, and the exact result-protocol shapes. Operators
can see and edit it: the backend seeds the factory default to
`.openfactory/skills/implementer/SKILL.md` and injects it from there; see above.

## Result protocol

Headless agents cannot block on interactive `question`/permission prompts, so OpenFactory defines a
sentinel the agent must emit as its **final line**:

```text
OPENFACTORY_RESULT: {"status":"question","question":"…"}
OPENFACTORY_RESULT: {"status":"done","summary":"…","changed_files":["…"]}
OPENFACTORY_RESULT: {"status":"done","goal_title":"…","plan":"…","items":[{"title":"…","contribution":"…"}]}
```

The first two shapes are the implementer's; the third is the planner's — the structured
plan: `goal_title` names the goal (the tracker label that groups the plan's issues),
`plan` is the brief numbered outline (the introduction every filed issue carries), and
`items` holds one entry per plan step in step order, its `title` naming the contribution
and its `contribution` stating what the item delivers toward the goal. Only shaped
items survive parsing; the plan workflow validates the whole proposal before anything
reaches the tracker, and files one issue per item — a GitHub-safe label derived from
the goal title (truncated with a stable hash when the title exceeds GitHub's 50-character
limit), the plan as its introduction, the contribution as its in-scope section, and every
other step fenced out as the plan's other issues' work.

The driver parses the **last** occurrence of `OPENFACTORY_RESULT:` (falling back to the last fenced
JSON block). Malformed output degrades gracefully: the implementer treats the whole reply as a summary.

The graph maps `status=question` from either agent into a LangGraph `interrupt()`. On resume the
answer is passed back into the same session. This keeps OpenCode one-shot per send while still
supporting human-in-the-loop through the cockpit.

## Persistent sessions

Each run owns **one OpenCode session that lives on disk, not in memory**. The graph state carries
only a small handle — `{instance_id, session_id, attempts}` — so restarts, interrupts, and idle
waits are harmless:

- **open** — the backend creates `data/agents/<run>/`, mints a per-instance gateway
  token (`OPENFACTORY_AGENT_KEY_TTL`, default `24h`), and returns the handle. When the directory
  already exists (backend restart, resumed run) it **reattaches** instead.
- **send** — every message (initial task, clarification answer, or check report) runs a fresh
  `docker run --rm` container that continues the same session:

  ```bash
  opencode run --standalone --archived --auto --format json \
    --session <session-id> "<message>"
  ```

  `--session` continues the id or creates it on the first send, so the backend can mint the id
  upfront. Session state persists because the per-instance directory is mounted at
  `/opencode-session` with `XDG_DATA_HOME=/opencode-session` (OpenCode stores under
  `<data home>/opencode`). The mount is a top-level path, **not** `~/.local/share/opencode`:
  Docker pre-creates bind-mount targets as root, which would leave `~/.local` root-owned
  inside the container and break OpenCode's own `~/.local/state` writes with `EACCES`.
  Nothing else about the container survives.
- **close** — revokes the token and deletes the instance directory. The graph's final node closes
  on success; the runner closes on failure or cancellation; a **startup reconciler** closes
  anything left behind (keeping sessions of runs that can still resume) and force-removes stray
  containers by their `openfactory.managed` label.

The per-instance key is stored in `meta.json` **next to** (never inside) the mounted session
directory, mode `0600`. A key that expires while the run waits on a human interrupt is re-minted
transparently on the next send; a rejected key is retried once with a fresh one. Rate-limited
sends (`429`) surface as a structured result and are retried with backoff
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

A fix round amends the single run commit, re-rebases and re-runs both gates. Every check runs
(no early exit); failures are aggregated into a short report that is sent back into the persistent
session with fix instructions. After `OPENFACTORY_ESCALATION_THRESHOLD` failed gate rounds
(default 3) the `escalation` node pauses on a `graph_decision` interrupt: **Continue** (resetting
the count) or **Cancel** (which ends the run as `cancelled`). Rebase conflicts go straight back
to the agent and never count toward escalation.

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
  --volume <host-agents-dir>/<run>/session:/opencode-session \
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

The backend issues a per-instance gateway token scoped to `coder`, `planner`, and
`switch/*` when the session opens
and revokes it on close. The sandbox never sees the provider credential — the token is
only useful against the backend's own proxy, which swaps in the real key server-side
(unless per-run tokens are explicitly disabled, in which case one shared token serves
the same boundary).

The workspace bind source must be the **host** path; when the backend itself runs in a container,
`OPENFACTORY_HOST_WORKSPACES_DIR` bridges container path → host path, and
`OPENFACTORY_HOST_AGENTS_DIR` does the same for session directories.

Only the work tree is mounted. The run's git metadata lives in a separate git dir
(`OPENFACTORY_GIT_DIRS_DIR`, default `.openfactory/data/gitdirs/<run>.git`) that the sandbox never
sees, and the workspace contains no `.git` at all — a compromised agent cannot rewrite config or
hooks that the backend would later execute. The backend addresses the repo explicitly
(`git --git-dir … --work-tree …`) for clone/commit/diff/push.

## Why not `opencode serve` yet?

`opencode serve` + the HTTP API would let us answer native permission/question prompts live and
stream structured events. That is richer but heavier. OpenFactory uses one-shot `run` per send,
with the session persisted on disk so every send continues the same conversation, and
graph-mediated questions (`docs/architecture.md#6-human-in-the-loop-protocol`). We keep the
`AgentRunner` interface so a server-backed runner can replace the CLI runner later.
