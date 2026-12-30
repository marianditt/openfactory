# AI accounts and models

Agents work with the AI accounts you connect in the cockpit. Each account belongs to the
provider's own command-line program, which OpenFactory runs unmodified in a container. The
program signs in, stores its login, and talks to its provider directly.

| Account | What you can use | Program |
| --- | --- | --- |
| OpenCode | Free models, the Go subscription, Console pay as you go | OpenCode 2.6.7 |
| Claude | A Claude subscription, an Anthropic Console account, SSO | Claude Code 2.1.358 |

## Connect an account

**Settings > AI accounts > Connect** opens a window with the provider's sign-in. OpenFactory
passes that window through and neither logs nor stores its contents. **Disconnect** signs out
and deletes the stored login, and so does `openfactory reset` (unless you add `--keep-data`).

Claude Code may not be redistributed, so there is no published image for it. The first sign-in
downloads the pinned version from npm and builds the image on your machine.

You use every account under its provider's terms. Check that they cover your use.

## Quality levels

**Settings > Agents** offers three levels. Each sets the models of all agents:

- **Economical**: free and low-cost models first.
- **Balanced** (the default): strong models where they matter most.
- **Best quality**: the strongest models. This uses your limits faster.

A level uses only models from connected accounts that answer a short test. It is applied again
when you connect or disconnect an account. The lists are in
`src/backend/openfactory/presets.py`, the only place that names default models.

**Customize** shows each agent's own list. New models have to answer a test before the list is
saved. After a change of your own, no level is selected until you choose one again.

Free OpenCode models carry a warning, because the provider may keep prompts and answers,
including your code, and use them to improve its models.

## When a limit is reached

An agent uses the first model in its list that is connected and not at its limit.

1. A limit that resets within a short time, or without a known reset, is retried first
   (`OPENFACTORY_AGENT_RATE_LIMIT_RETRIES`, `OPENFACTORY_AGENT_RATE_LIMIT_BACKOFF`).
2. Any other limit switches to the next model at once. That model starts a new conversation with
   the same brief, the agent's memory, and a list of the files already changed.
3. The next round goes back to the preferred model when its limit has reset. Without a known
   reset time, that is after `OPENFACTORY_AGENT_LIMIT_COOLDOWN` seconds (default 1800).
4. When every model is at its limit, the run pauses. The Inbox shows when the first one works
   again. Continue then, or connect another account and continue at once.

Only limits cause a switch. Other errors fail the round as before. A switch does not count as a
failed attempt. Each step names the account and model of every attempt and the reason for a
switch. An expired login pauses the run until you sign in again.

## Add an account type

An adapter implements the `Harness` protocol in `src/backend/openfactory/harnesses/base.py`:
its image, hosts, sign-in, configuration, command line, and how to read its output. Register it
in `harnesses/__init__.py`. `test_harnesses.py` and `test_agent_runner.py` hold the contract that
every adapter must meet. Nothing outside `harnesses/` and `presets.py` may name a program,
provider, or model.
