# ADR 1: TypeScript without runtime dependencies

**Context:** The factory must be reliable and simple, and has a server and a web page.

**Decision:** One language for both. Node runs TypeScript directly and includes the web server, SQLite
and the test runner, so there is no build step and no runtime dependency.

**Consequences:** There is nothing to upgrade but Node. A richer interface may need a framework later;
that is a new decision.
