# ADR 0045: The tester and the implementer ask the orchestrator

- Status: accepted
- Date: 2026-12-30
- Amends: ADR 0028 (clarify routing), ADR 0031 (hub and spoke), ADR 0032 (closed decisions)

## Context

A question of the tester or the implementer went straight to the human. Nearly all of them were
about names, signatures, or files, which the human does not know and the orchestrator can look up.
"Ask the orchestrator" was no help: the reply went back to the asker, and the orchestrator never
saw the question.

Many of these questions had one cause. The orchestrator had to name the functions a test calls, but
its contract also forbade it to add any design. So briefs left names and signatures open.

## Decision

- **A delegate's question goes to the orchestrator**, with who asked, the exact text, and the files
  changed before asking. The asker's next brief is the answer.
- **The question stays open until that brief.** It survives questions to the human, rounds of the
  other delegate, conflicts, and escalations. A `commit` meanwhile is an invalid decision: it gets
  the one correction round, then goes to the human.
- **The orchestrator asks the human** what the repository and the prompt cannot settle. The reply
  comes back to it, not to the delegate.
- **A round that ends with a question counts** towards the delegate's round limit, so two agents
  cannot keep asking each other forever.
- The planner and the reviewers still ask the human: their questions are about what to build.
- A delegate that no AI account can run still pauses the run for the human.

- **The orchestrator decides the interface between the delegates**: location, export, complete
  signature, and types, also for code that does not exist yet. Both get it in the same words. The
  tester never gets the source behind it, and the implementer is not told that tests need it.
- **The one exception is a helper that only tests use.** The tester may see it whole, writes its own
  at a test path, and the implementer removes the original.

## Consequences

- What the human says never reaches a delegate directly. The orchestrator relays it under the same
  rules as every brief.
- An answer costs one more orchestrator round.
- A run that waits on a delegate's question cannot continue after the upgrade.
