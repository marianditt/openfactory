# Specification

This is the target, not the present state. "Must" is binding and "should" is a goal. **[P]** marks a
proposal that the Product Owner has not explicitly confirmed.

## 1. Purpose

- **1.1** The factory must cover discovery, delivery, operation, maintenance and upgrades.
- **1.2** It must manage only products it created, each in one monorepo under its full control.
- **1.3** It must enforce one quality standard and stay neutral about technology.
- **1.4** Enforced best practice must take precedence over configuration.

## 2. Non-negotiable controls

- **2.1** Agents must never have access to production secrets or data.
- **2.2** The audit trail must never be altered or disabled.
- **2.3** No change may reach production without passing its quality gates.

## 3. Roles

- **3.1** The human is the Product Owner, accountable for vision, priorities, product behaviour, risk
  and quality trade-offs. The factory is expert advisor and delivery team.
- **3.2** Significant product decisions must come with facts, options, consequences and a
  recommendation.
- **3.3** Agents must ask when the intent is unclear. They must never ask for technical information.
- **3.4** Any agent may challenge any decision at any time, with evidence. Dissent is recorded, and
  the decision is carried out within section 2.
- **3.5** Decisions must be recorded and may change at any time.
- **3.6** Before a question reaches the Product Owner, another agent must try to answer it from the
  brief and earlier decisions.
- **3.7** Decisions that are hard to reverse must be asked at once. Easily reversed ones must be
  grouped.
- **3.8** The factory must measure how often its recommendations are rejected, and offer to decide
  alone where that almost never happens.
- **3.9** Humans must change the product only through the factory.
- **3.10 [P]** The factory must prepare whatever needs human authority, such as payments.
- **3.11** The interface must be designed for phones first.

## 4. Lifecycle

| State | Artifact | Leaves the state when |
|---|---|---|
| Discovery | Brief | the Product Owner approves it |
| Outlined | Roadmap, epics, outlines | its milestone is next |
| Refined | Issue with acceptance criteria | it is ready and its dependencies are met |
| Planned | Plan against an exact commit | it passes adversarial review |
| Verified | Increment deployed behind a feature flag | all criteria are proven |
| Released | Active, monitored feature | feedback enters discovery |

- **4.1** Planning must assess the present, define the target, derive measurable milestones and refine
  only the next one. The plan is reviewed after each milestone.
- **4.2** Issues must be concise, describe outcomes and never mention code.
- **4.3** A picked issue must be refined into a detailed plan. Product conflicts go to the Product
  Owner before implementation.
- **4.4** Dependencies between issues must be machine-readable and drive scheduling.
- **4.5 [P]** When facts change, only the affected items must return to an earlier state.

## 5. Engineering

- **5.1** Increments must be as small as possible, releasable and valuable.
- **5.2** Implementers must write unit tests. Independent QA must write acceptance tests, which
  implementers may run but not change.
- **5.3** Every increment must pass adversarial review by a different model, from another provider
  where possible. Cheap checks come first, the most capable reviewer last.
- **5.4** Only requested functionality may be built.
- **5.5** Every defect, smell or violation found must be fixed before the issue closes, whatever its
  size.
- **5.6** An agent must regularly search the repository for smells and explain them to the Product
  Owner in plain words. A second agent must challenge each finding and its explanation.
- **5.7** Deterministic automation must be preferred over agents.
- **5.8** Solutions must be chosen in this order: official documentation, industry standards, common
  patterns, cleanest design. **[P]** Consistency always applies, and security standards outrank
  examples in documentation.
- **5.9** Dependencies must be pinned to the latest stable version after seven days, which verified
  security fixes skip. Older versions need a temporary permission.

## 6. Quality and evidence

- **6.1** The highest applicable standards must apply from the first increment. Only the Product Owner
  may lower them, on record.
- **6.2** They cover code, tests, documentation, usability, accessibility, security, privacy,
  performance, delivery, observability, KPIs and recovery.
- **6.3** Requirements must live in the repository. Each acceptance criterion must map to exactly one
  given-when-then test.
- **6.4** Static tools must keep all links and anchors correct.
- **6.5** Each release must have one document that links every quality claim to its evidence and code.
- **6.6 [P]** That document must be generated, belong to an exact version and show gaps.

## 7. Operations

- **7.1** Increments must deploy automatically and stay inactive until the Product Owner releases them.
- **7.2** Monitoring should reveal problems before customers notice.
- **7.3** Incidents must first return to a safe state and then be fixed forward. Rollback is the last
  resort.

## 8. Platform

- **8.1** No run may get stuck. **[P]** Each ends within limits as completed, awaiting a decision or
  failed with a diagnosis.
- **8.2 [P]** Deterministic code must control every state change and survive crashes.
- **8.3 [P]** Lack of progress must lead to a defined escalation.
- **8.4** Claude Code and OpenCode must be interchangeable.
- **8.5** Agents must have full freedom inside isolated sandboxes.
- **8.6** All actions, decisions and stated reasons must be recorded.
- **8.7** The last released factory must build the next one. **[P]** It never changes itself during a
  run.
