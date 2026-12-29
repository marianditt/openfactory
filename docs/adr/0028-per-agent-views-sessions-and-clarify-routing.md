# ADR 0028 — Per-agent views and sessions, and role-tagged clarifications

- Status: Accepted (amended 2026-12-23 by ADR 0029: the drafter is replaced by the orchestrator)
- Date: 2026-12-21
- Amended by: ADR 0040 (the implementation reviewer sees the human's answers)

## Context

ADR 0014 gave each run **one** persistent OpenCode session, mounted per send, and
that was right while one implementer owned the whole run. ADR 0026's relay breaks
both halves of that assumption. One shared session would let every role read every
other role's conversation: the implementer would see the tests written to falsify
it, the tester would see the implementation its tests must stay unbiased against,
and the orchestrator's routing chatter would ride along into coding rounds — the
information barrier (ADR 0027) would exist in the tooling and die in the context
window.

The `agent_question` interrupt was equally single-agent: nothing named *who* asked.
With four roles able to ask, the cockpit could not say whose session the human was
answering, and the graph could not reliably route an answer back — a resume would
have to guess the asker from the graph's position, exactly the kind of stateful
inference that breaks across a restart.

Meanwhile ADR 0015's skills had drifted from their purpose: seeding
operator-editable `SKILL.md` files into the state directory made every agent's
contract — the thing the factory's guarantees are written in — into local
configuration. A relay whose roles must be *known* (the tester blind to source, the
implementer blind to tests) cannot ship contracts an operator can silently edit
away.

## Decision

**Every agent owns its view, its session, and its questions; the operator owns only
its model.**

- **Sessions are per (run, agent).** Each role that runs in a run gets its own
  persistent OpenCode session at `data/agents/<run>/<agent>/`: the session store
  (`session/`, mounted per send at `/opencode-session`) and the backend-private
  `meta.json` (session id, the agent, the per-instance gateway key — never mounted).
  The LangGraph state carries only a small role-keyed handle
  `{instance_id, session_id, attempts, agent}`. A send mounts exactly one role's
  session, so no role's conversation can cross into another's context by
  construction. `done` closes every role's directory; the runner does on failure or
  cancellation; the startup reconciler sweeps anything left.

- **Views are frozen listings, not live trees.** `prepare` builds one repository
  listing per view from the manifest and parks it in the graph state:
  `repo_context` (the full tree, for the read-only roles), `repo_context_blind`
  (minus every declared test path, for the implementer),
  `repo_context_tests` (the declared test paths alone, for the tester). The same
  globs become that role's OpenCode permission `read`/`edit` denies and its
  `workspace_bulk_fs` scope; the read-only roles receive no mutation tool at all.
  A role that could not see a path in its listing cannot reach it with a tool
  either.

- **`clarify` is role-tagged.** The implement workflow's question interrupt is a
  new kind, `clarify`, whose payload names `agent` (orchestrator, tester, implementer,
  reviewer — the card says who is asking) and `return_to` (the asking role's node).
  On resume, the `clarify` node routes the answer back into **the asking role's
  own session** — the same send, the same conversation — and no other agent ever
  sees it. At most one question per round per agent; a question never counts as a
  failed round and never escalates. The plan workflow keeps `agent_question`: its
  single-agent interview has no asker to name.

- **Skills are factory-owned constants.** Each role's skill is its complete
  contract, defined in the factory's source and injected verbatim into the run's
  workspace; there is no operator-writable artifact behind it. The cockpit's agent
  settings page displays every skill read-only (fed by `GET /api/agents`); the one
  operator decision per agent is its model, picked per role with a preflighted
  picker (`PUT /api/agents/{name}/model`). This supersedes the seeded,
  operator-editable skill files of ADR 0015 — and keeps its other half, per-agent
  model selection, now extended to the relay's own-name aliases.

## Consequences

- ADR 0014's "one session per run" becomes "one session per (run, agent)"; the
  close/reconciler semantics carry over unchanged, applied per role directory.
- Gateway tokens must be scoped to every role's alias (coder, planner, orchestrator,
  tester, reviewer) plus `switch/*` (`KEY_MODELS`), since any role's session can be
  open at any time.
- The cockpit can finally render the question honestly: the clarify card names the
  asker ("Answer the tester…") and the phase graph's Clarify node follows
  `return_to`, so the human sees exactly where the answer goes.
- Because every role reads only its frozen listing, a mid-run repository change
  cannot silently widen what a later round believes exists; the listings are
  rebuilt only when `prepare` runs again.
- Roles outside the projection set have no view to build, so asking for one fails
  loudly instead of quietly handing over the full repository — the same
  fail-closed posture as the report sanitizer.
