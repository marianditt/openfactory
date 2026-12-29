# ADR 0040: The implementation reviewer sees the human's answers

- Status: accepted
- Date: 2026-12-29
- Amends: ADR 0028 (per-agent views, sessions, and clarify routing), ADR 0033 (run dossier)

## Context

A clarification's answer returned only to the agent that asked. The reviewer judged the change
against the task or issue alone, so it could not know that the human had changed or waived a
requirement along the way. In one run the human told the orchestrator to leave out a requirement of
the issue. The reviewer rejected the change five times for exactly that, and the run could not end.
Writing the decision into the repository did not help either: a claim in the change under review is
rightly not evidence.

The reviewer could ask the human questions, but its contract named only ambiguities as a reason, so
it repeated its rejection instead.

There were also two reviewers by now, one of them simply named `reviewer`.

## Decision

- **The factory hands over the human's words.** Every review round's inbox lists what the human
  answered in the run, oldest first, with the question and who asked: every clarification of every
  agent, and the notes beside escalation decisions. It is read from the stored interrupts, so no
  agent can alter it.
- **An answer outranks the prompt,** and a later answer an earlier one. Nothing else can waive a
  requirement, neither an agent's question nor a document in the change.
- **Only the implementation reviewer gets the list.** An answer can name tests or source, so it
  would cross the role views of the tester and the implementer.
- **It asks instead of repeating itself.** When a deviation looks deliberate, when answers leave
  open what applies, or when a rejection comes back unfixed, it asks the human.
- **Two reviewers, two names.** The role `reviewer` is now `implementation_reviewer`, beside
  `plan_reviewer`: in the code, the API, the events, and the escalations' `origin`. People read
  "implementation reviewer" and "plan reviewer".

## Consequences

- A decision the human makes once holds for the whole run.
- The reviewer still never sees briefs, gate reports, or the delegates' reports.
- The first start after the upgrade renames the role in the stored models, events, and interrupts.
  A paused run's checkpoint is not changed: a run waiting on the reviewer cannot continue.
