# ADR 0038: Projects declare their tools

- Status: accepted
- Date: 2026-12-27
- Amends: ADR 0023 (the toolchain in the checks image), ADR 0037 (broken setups)

## Context

The checks image shipped the tools that OpenFactory's own repository needs: Python, Node, and Go.
OpenFactory builds any kind of project, such as Android apps and robot software, and it must not
assume a language. Three other ways were considered:

- **A rich image** is never complete, is large for everybody, and its versions are never right.
- **An image from the user** makes them deal with technology that OpenFactory should handle, and
  the agents could not change it when a task needs a new tool.
- **A minimal image where setup installs everything** is slow, because it installs again in every
  round, and it cannot install system packages without root.

## Decision

- **The project declares, OpenFactory installs.** The checks image knows no language. `mise.toml`
  names the project's tools and system packages, `mise.test.toml` those that only its tests need.
- **mise** installs them. One format covers languages, command-line tools, and system packages,
  also from other package sources, and developers can use the same file on their machines.
- **One image per list.** Tools are installed as root in a container that sees only the two files.
  The result is saved under a hash of them and of the base image. Project commands still run
  without root and on a read-only filesystem.
- **Two files, because there are two authors.** The implementer owns the first and the tester the
  second. Each can add what its work needs without waiting for the other, and the implementer
  still learns nothing about the tests. The tester sees the names and versions of the project's
  tools. It also sees the check commands, which the implementer does not.
- **Failures go to whoever can solve them.** The agents own the tool files, so a failed
  installation or setup is a failed gate. Only a failure of Docker goes to the user, uncounted.
  This replaces the second setup run on the base commit of ADR 0037.

## Consequences

- A repository without `mise.toml` gets one with its next run.
- A new list costs minutes once, and an image can take gigabytes. The newest five are kept.
- The files can run commands as root while the image is built (`[hooks]`). That container has no
  login, no workspace, and no access to the host, and its result is used only for the same list.
- An entry with the version `latest` stays at what was installed until the list changes.
- Licenses are the user's to accept. The agents have to ask; the reviewer sees the change.
- Tools that mise cannot install need a system package or a source in the list.
