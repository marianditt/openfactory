# ADR 2: The recorded steps are the state

**Context:** A run must survive a crash at any moment and must always end.

**Decision:** A pure function derives the next step from the recorded steps. Every step starts from the
last saved files and can be repeated.

**Consequences:** Recovery is the normal path, not a special one. All limits are in one place and can
be tested with any sequence of outcomes.
