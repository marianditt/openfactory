# ADR 3: Every merge is a release, and its commits give the version

**Context:** The factory upgraded to whatever was on `main`, even if its checks were still running or
had failed. Nobody could name the version in use.

**Decision:** When the checks pass on `main`, GitHub publishes a release. Its number follows
[Semantic Versioning](https://semver.org) and is derived from the
[Conventional Commits](https://www.conventionalcommits.org) since the last release:

| Commit | Number | Example |
|---|---|---|
| `feat!:`, `fix!:` or a `BREAKING CHANGE:` note | major | 0.4.2 → 1.0.0 |
| `feat:` | minor | 0.4.2 → 0.5.0 |
| Everything else | patch | 0.4.2 → 0.4.3 |

Numbers restarted at 0.0.0 with the rebuilt factory.

**Two choices within the standards:**

- Documentation and internal changes are also released, as a patch. Common tools skip them, but then
  the newest release would differ from `main`.
- A breaking change raises the major number even before 1.0.0. Semantic Versioning leaves this open.
  One rule without exceptions is simpler, and the number always warns.

**Alternatives:** semantic-release and release-please do more than is needed here. The first adds many
dependencies to a job that may write to the repository. The second collects changes in an extra pull
request instead of releasing each merge.

**Consequences:** The Git tag is the only place that holds the version. Commit titles must be correct,
so the checks verify them and the crew must use them. If several merges arrive at once, one release
may contain them all.
