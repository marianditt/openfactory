# ADR 0027 — The manifest-driven test layout, and the views derived from it

- Status: Accepted
- Date: 2026-12-21

## Context

ADR 0026's relay needs a hard fact the factory never had: **which paths in the
repository are tests.** "The implementer never sees a test path" is unenforceable
without an exact answer, and no factory-wide rule can supply one. The conventions
differ per app and per toolchain: Python keeps separate `tests/` roots, Go colocates
`*_test.go` beside the source it tests, the cockpit's tests are `*.test.{ts,tsx}`
inside its own tree. A universal rule — "a `test/` directory", a filename suffix —
either misses tests (and the barrier leaks) or swallows source (and blinds the
implementer to its own code). The one existing test heuristic, the checks-discovery
rule "a `tests/` directory → pytest", answers *which checks to run*, not *which
files are tests*; it cannot be the barrier's source of truth.

A guess would also be unfixable from inside a run: misclassification discovered
mid-run means a run already shaped around the wrong tree.

## Decision

**The repository declares its own layout, and the factory derives everything from
that one contract.**

- **The `apps:` registry.** A repository that wants OpenFactory's workflows declares
  its layout in its root `openfactory.yaml` under `apps:` — one entry per app, each
  naming the directory that owns the app's source (`path`, a literal directory under
  the physical source root `src/`) and the repo-relative globs that name its test
  files (`tests`). There is no language field: the globs encode the toolchain's
  convention, so colocated Go/TS test files and separate Python-style test roots are
  equally valid.

- **Validated, never trusted.** `prepare` loads and validates the registry before
  any agent sees the workspace: a declared app must exist; source paths may not
  overlap; a test glob may point into its own app's path or outside every app path,
  never into another app's; two apps' globs may not claim one file; and every path
  under `src/` must classify as the source or a test of exactly one app. Every
  failure names the app path and the offending glob, and the run stops at `prepare`.
  A workspace without the manifest is no contract at all — it loads as an empty
  registry, nothing is validated, every path classifies as an ordinary repo file,
  and no barrier is erected. A root `openfactory.yaml` that belongs to some other
  tool is left alone unless it declares OpenFactory's `apiVersion` or carries an
  `apps:` mapping.

- **One classification, every consumer.** The union of every app's declared test
  globs, in declaration order, drives all of it, from the same matcher
  (`Layout.classify` / `glob_matches`):

  - the **frozen repository listings** built at `prepare` — the full listing for the
    read-only roles, the listing minus every declared test path for the implementer,
    the declared test paths alone (plus the directories they anchor under,
    scaffolded so new tests can be created) for the tester;
  - the **OpenCode permission denies** — the implementer's declared test paths
    become read *and* edit denies, with brace alternations expanded so no matcher
    widens them, and the manifest itself is denied to the narrow views, since it
    names the bounds;
  - the **bulk tool's scope** — `workspace_bulk_fs` enforces the same allow/deny
    globs for the two writing roles, so no role can bypass its view through bulk
    selectors;
  - the **tester's `changed_files` validation** — an out-of-glob entry fails the
    round by name;
  - the **gate-report sanitizer** — a failing check reaches the implementer reduced
    to the failing names and the *non-test* source paths and lines they flag, and
    the filter fails closed: a report that cannot be proven clean never crosses.

## Consequences

- A repo that declares no tests hands the tester nothing — which is exactly as
  narrow as it sounds, and the empty allow list survives as empty rather than
  widening into a default.
- This repository dogfoods the contract: its own `openfactory.yaml` declares the
  backend (`src/backend`, tests `src/backend/tests/**`), the CLI (`src/cli`, tests
  `src/cli/**/*_test.go`), and the cockpit (`src/frontend`, tests
  `src/frontend/src/**/*.test.{ts,tsx}`).
- The manifest rides into every projected view that hides nothing it names — it is
  the shared contract that names the view's bounds — but never into the
  implementer's, which hides exactly what it names; nor is it role content: no
  change a role makes can own it.
- The views module can also **materialize** a role's view (`project` /
  `copy_back`) — a directory holding only the role's content, merged back with
  every changed path validated against the view, failing loudly on a rogue path.
  Production runs today enforce the barrier with frozen listings, permission
  denies, tool scopes, and the sanitizer; the projection machinery is the
  ready-made escalation if listing-level enforcement ever proves insufficient.
- The checks-discovery heuristics are unchanged and remain about running checks;
  the registry is about classifying paths. The two answer different questions and
  do not share a rule.
