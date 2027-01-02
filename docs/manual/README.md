# User manual

## Install

You need Linux on x86-64 with systemd, Git, Docker, Node 24.18 or newer, and `gh`, signed in to
GitHub.

    curl -fsSL https://raw.githubusercontent.com/marianditt/openfactory/main/scripts/install.sh | sh
    openfactory up

| Command | What it does |
|---|---|
| `openfactory up` | Starts the factory, now and after every restart of the machine |
| `openfactory down` | Stops it. Unfinished runs continue after the next start |
| `openfactory upgrade` | Switches to the newest version, or back if that does not work |
| `openfactory uninstall` | Removes the factory, but keeps your runs and sign-ins |
| `openfactory login claude` | Signs in to Claude. `login opencode` is for paid OpenCode models |

The free OpenCode models need no account. Their providers may learn from the code they see.

## Use it on your phone

The factory listens only on its own machine. [Tailscale](https://tailscale.com/kb/1312/serve) brings
it to your phone, encrypted:

    tailscale serve --bg 4100

Everyone in your Tailscale network can then use the factory. It has no user accounts.

## Work with it

1. **Describe** what should change, and choose two different models. The lead plans and reviews, the
   builder writes the code.
2. **Decide** when a run needs you. Your answer starts a new plan.
3. **Review** the finished pull request on GitHub and merge it.
4. **Upgrade** the factory with `openfactory upgrade`.

A run stops when its work was rejected three times or a step broke three times. The step shows the
reason. Tell the crew what to do, and it continues: after a broken step with that step, otherwise
with a new plan.

## Where your data is

Everything about your runs is in `~/.local/state/openfactory`. Nothing in it is ever deleted.
