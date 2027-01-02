# User manual

## Install

You need Linux on x86-64 with systemd, Git, Docker, Node 24.18 or newer, and `gh`, signed in to
GitHub.

    curl -fsSL https://raw.githubusercontent.com/marianditt/openfactory/main/scripts/install.sh | sh
    openfactory up

| Command | What it does |
|---|---|
| `openfactory up` | Starts the factory, now and after every restart of the machine, and shows its address |
| `openfactory down` | Stops it. Unfinished runs continue after the next start |
| `openfactory upgrade` | Switches to the newest [release](https://github.com/marianditt/openfactory/releases), or back if that does not work |
| `openfactory uninstall` | Removes the factory completely, **with your runs and sign-ins**. Pull requests stay on GitHub |
| `openfactory login claude` | Signs in to Claude. `login opencode` is for paid OpenCode models |

The free OpenCode models need no account. Their providers may learn from the code they see.

## Use it on your phone

Connect the machine and your phone to the same [Tailscale](https://tailscale.com/download) network.
Then open the address that `openfactory up` shows, such as `http://100.101.102.103:4100`. Nothing else
needs to be set up. Tailscale encrypts the connection.

The factory has no user accounts: everyone in your Tailscale network can use it. Nobody else can
reach it, and the machine's public address does not work.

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

Everything about your runs is in `~/.local/state/openfactory`. Only `openfactory uninstall` deletes it.
