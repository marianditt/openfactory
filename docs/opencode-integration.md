# OpenCode integration

How OpenFactory drives headless OpenCode inside a sandbox, and how the agent talks back.

Based on OpenCode **V2** docs (`opencode.ai/docs`). Verify against
<https://opencode.ai/docs/> when upgrading.

## Install & run

- Sandbox image installs the CLI with `npm install -g @opencode/cli`
  (the npm postinstall selects the native binary for the platform).
- Headless command (one-shot, machine-readable):

```bash
opencode run \
  --standalone \        # private server, no shared background service
  --archived \          # keep scripted sessions out of inbox/session lists
  --auto \              # auto-approve remaining `ask` rules (denies still win)
  --format json \       # newline-delimited JSON events
  --agent factory-builder \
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
.opencode/agents/factory-builder.md
.opencode/skills/openfactory/SKILL.md
```

### `opencode.json` (shape)

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "model": "factory/coder",
  "default_agent": "factory-builder",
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
    { "action": "shell", "resource": "git push *", "effect": "deny" },
    { "action": "shell", "resource": "sudo *", "effect": "deny" }
  ],
  "providers": {
    "factory": {
      "name": "OpenFactory Gateway",
      "env": ["OPENFACTORY_LLM_KEY"],
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://litellm:4000/v1",
        "apiKey": "{env:OPENFACTORY_LLM_KEY}"
      },
      "models": {
        "coder":   { "modelID": "coder",   "name": "Factory Coder" }
      }
    }
  }
}
```

Notes:
- We use a **custom OpenAI-compatible provider** rather than OpenCode's experimental native
  LiteLLM provider. It is stable, explicit, and still routes all traffic through LiteLLM.
- `permissions` is ordered; the **last matching rule wins**, so broad `allow` comes first and
  specific `deny` rules follow.
- Default OpenCode policy allows `external_directory` access; we must deny it explicitly.
- The container network is the real egress boundary; permissions are defense in depth.

### Agent files

`.opencode/agents/factory-builder.md`:

```markdown
---
description: Implements a coding task inside the workspace.
mode: primary
model: factory/coder
---

You are the OpenFactory builder. Understand the task and the repository, then implement it.
If a single clarification is genuinely required, ask exactly one question and stop.
...
```

### Skills

`.opencode/skills/openfactory/SKILL.md` is discovered automatically. It documents repository
conventions and the result protocol.

## Result protocol

Headless agents cannot block on interactive `question`/permission prompts, so OpenFactory defines a
sentinel the agent must emit as its **final line**:

```text
OPENFACTORY_RESULT: {"status":"question","question":"…"}
OPENFACTORY_RESULT: {"status":"done","summary":"…","changed_files":["…"]}
```

The driver parses the **last** occurrence of `OPENFACTORY_RESULT:` (falling back to the last fenced
JSON block). Malformed output degrades gracefully: the builder treats the whole reply as a summary.

The graph maps `status=question` from the builder into a LangGraph `interrupt()`. On resume the
answer is passed back into the builder prompt. This keeps OpenCode one-shot while still supporting
human-in-the-loop through the cockpit.

## Sandbox invocation

The backend launches a sibling container via the Docker socket:

```bash
docker run --rm --init \
  --name openfactory-job-<run> \
  --network openfactory-sandbox \        # internal network; only LiteLLM is reachable
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  --tmpfs /run:rw,noexec,nosuid,size=64m \
  --tmpfs /home/agent:rw,noexec,nosuid,size=256m \
  --volume <host-workspace>:/workspace \  # work tree only: git metadata stays outside the mount
  --workdir /workspace \
  --user 1000:1000 \
  --cap-drop ALL \
  --security-opt no-new-privileges:true \
  --ipc private \
  --pids-limit 256 --memory 2g --memory-swap 2g --cpus 2 \
  --ulimit nofile=1024:2048 \
  --env HOME=/home/agent \
  --env OPENFACTORY_LLM_KEY \           # forwards the backend's per-invocation key, value not in argv
  openfactory-sandbox:dev \
  opencode run --standalone --archived --auto --format json \
    --agent factory-builder --model factory/coder "<prompt>"
```

The backend issues a short-lived LiteLLM virtual key scoped to `coder`, sets it in the
`docker run` process environment, and revokes it after the invocation. The sandbox never sees the
LiteLLM master key (unless virtual keys are explicitly disabled for local development).

The workspace bind source must be the **host** path; when the backend itself runs in a container,
`OPENFACTORY_HOST_WORKSPACES_DIR` bridges container path → host path (the legacy
`OPENFACTORY_HOST_WORKSPACES` alias is also accepted).

Only the work tree is mounted. The run's git metadata lives in a separate git dir
(`OPENFACTORY_GIT_DIRS_DIR`, default `.openfactory/data/gitdirs/<run>.git`) that the sandbox never
sees, and the workspace contains no `.git` at all — a compromised agent cannot rewrite config or
hooks that the backend would later execute. The backend addresses the repo explicitly
(`git --git-dir … --work-tree …`) for clone/commit/diff/push.

## Why not `opencode serve` yet?

`opencode serve` + the HTTP API would let us answer native permission/question prompts live and
stream structured events. That is richer but heavier. OpenFactory uses one-shot `run` with
graph-mediated questions (`docs/architecture.md#6-human-in-the-loop-protocol`). We keep the
`AgentRunner` interface so a server-backed runner can replace the CLI runner later.
