# User manual

## Set up

You need Linux on x86-64, Docker, Node 24.18 or newer, and `gh`, signed in to GitHub.

    npm run sandbox          # builds the agents' machine
    npm run login:claude     # only for Claude models
    npm run login:opencode   # only for paid OpenCode models
    npm start

The free OpenCode models need no account. Their providers may learn from the code they see.

## Use it on your phone

The factory listens only on its own machine. [Tailscale](https://tailscale.com/kb/1312/serve) brings
it to your phone, encrypted:

    tailscale serve --bg 4100

Everyone in your Tailscale network can then use the factory. It has no user accounts.

## Keep it running

    systemd-run --user --unit openfactory --working-directory "$PWD" npm start

`systemctl --user stop openfactory` stops it. Runs continue after the next start.

## Work with it

1. **Describe** what should change, and choose two different models. The lead plans and reviews, the
   builder writes the code.
2. **Decide** when a run needs you. Your answer starts a new plan.
3. **Review** the finished pull request on GitHub and merge it.
4. **Update** the factory with `git pull`, `npm run sandbox` and a restart.

A run stops when its work was rejected three times or a step broke three times. The step shows the
reason. Tell the crew what to do, and it continues: after a broken step with that step, otherwise
with a new plan.

## Where your data is

Everything about your runs is in `~/.local/state/openfactory`. Nothing in it is ever deleted.
