# Upgrading

## To the release with AI accounts

This release changes how agents reach their models. Upgrade as usual, then sign in once.

**What you do**

1. Finish or cancel running work. A run that was paused continues after the upgrade, but its
   agents start new conversations.
2. Upgrade in **Settings > System** or with `openfactory upgrade`.
3. Open **Settings > AI accounts** and connect the accounts you want to use.
4. Check **Settings > Agents**. Your earlier model choices are kept. Choose a quality level if you
   prefer the new defaults.

**What changes**

- API keys are gone. OpenFactory removes the old ones from its `.env` and does not copy them into
  the new sign-in. You can delete them at the provider.
- Custom OpenAI-compatible endpoints and model connector plugins are no longer supported.
- The sandbox images follow the installed release. Earlier versions stayed on the images of the
  first install. An image of your own in `OPENFACTORY_AGENT_IMAGE` or `OPENFACTORY_CHECKS_IMAGE`
  is kept.
- The API refuses requests from other websites. If you serve the cockpit from a different host
  than the API, put both behind one address.
- The login is now available to the program in the agent's container. See the
  [security model](architecture.md#7-security-model).

The upgrade changes the database. To go back to an older release, restore a copy of the state
directory from before the upgrade.
