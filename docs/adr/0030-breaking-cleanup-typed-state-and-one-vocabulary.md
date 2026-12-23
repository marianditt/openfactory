# ADR 0030 — Breaking cleanup: typed state, one vocabulary, no compatibility

- Status: Accepted
- Date: 2026-12-23
- Amends: ADR 0029 (which kept several compatibility shims while replacing the
  drafter)

## Context

ADR 0029 replaced the drafter with the orchestrator and typed the agent
protocol — but it kept every shim that let *old checkpoints, old event
streams, and old names* keep working: checkpoint fields stored as dicts and
re-validated at every boundary, a `_feedback_of` coercion for pre-typing
checkpoints, a legacy single-handle field beside the role-keyed map, one
overloaded `graph_decision` interrupt kind for both the implement workflow's
escalation and the plan workflow's confirm (distinguished by sniffing payload
fields), an escalation phase that borrowed the failing loop's phase id (so the
cockpit needed a whole inference layer to render it), node ids that did not
match their roles (`orchestrate`, `code`, `agent_review`), a `factory/coder`
gateway alias for the implementer, a cwd-relative state directory, and a legacy
global checks fallback beside the per-repo config.

Each shim existed to make an upgrade invisible. Together they made the system
harder to reason about than the thing they protected: two names for every
agent node, two shapes for every checkpoint field, and a frontend that
re-derived what the backend already knew.

## Decision

OpenFactory is pre-1.0 and self-hosted; a breaking cleanup is cheaper than
carrying the shims. **No compatibility layer is kept and no existing data
structures are migrated.** A backend upgrade cancels runs still in flight
rather than reviving their old-shaped checkpoints; event streams and interrupt
rows written by an older backend render best-effort, never crash a card.

1. **Typed checkpoint state, no dict round-trips.** `RunState` carries the
   domain models themselves: `dict[str, AgentHandle]`, `ConflictReport`,
   `DelegateDecision`, `ReviewFeedback`, `PlanProposal`, `list[IssueLink]`.
   `AgentHandle.to_dict`/`from_dict` are gone. `_feedback_of` is gone.
2. **A closed result union.** An agent result is exactly one of
   `AgentQuestion`, `AgentDone`, or `AgentFailure`, discriminated by `status`.
   A `done` result *always* carries its role-typed `AgentResultDone` payload;
   the mirror fields (`summary`, `changed_files`) that duplicated the payload
   are gone. The graph's loud validation (`_validate_done`,
   `_protocol_breach`) stays as the boundary against raw wire shapes.
3. **Agent nodes are named for their roles.** `orchestrate` → `orchestrator`,
   `code` → `implementer`, `agent_review` → `reviewer`. A clarify's
   `question_agent` is its `return_to`, so the routing map is the identity and
   the cockpit's phase ids, the clarify routing, and the roster are one
   vocabulary.
4. **Distinct decision kinds.** `graph_decision` is gone. The implement
   workflow's Continue/Cancel decision is `escalation`; the plan workflow's
   file-or-refine decision is `plan_confirm`. The store's resume-verification
   eligibility matches the kind, not a choices list, and the respond API
   validates choices per kind.
5. **The escalation is a real phase.** It emits its own
   `phase.started`/`phase.finished` events under the `escalation` phase id,
   carrying the failing loop's `origin` (`checks`, `tests`, `reviewer`, or
   `conflicts`). The cockpit folds it like any other node; the
   borrowed-phase-id inference (`ESCALATABLE`, `gateResult`, `failingNode`)
   and the payload sniffing (`isEscalationPayload`) are gone.
6. **One alias per role.** The implementer rides `factory/implementer`; the
   historical `factory/coder` alias and every `coder`-named setting, manifest
   field, connector preset, and gateway scope are renamed to match.
7. **Root-anchored state.** `.openfactory/` is anchored to the discovered
   project root (walking up from the cwd to a project marker), not the cwd
   itself, and the settings read exactly one env file — the state directory's
   generated `.env` (plus the container's `/state/.env` mount).
8. **No legacy checks fallback.** A repository's saved checks (edited or
   discovered in the cockpit) are the gate; with none saved, the manifest's
   `checks:` entries are the whole gate. The global
   `OPENFACTORY_STATIC_CHECK_COMMAND` / `OPENFACTORY_CHECKS_AUTO` fallbacks
   are removed from the settings, the public config, and the docs.
9. **Strict checkpoint serde.** `LANGGRAPH_STRICT_MSGPACK=true` is set by the
   package itself before any LangGraph serde import, so an unregistered type
   can never slip into the checkpoints: deserialization is blocked, not
   warned.
10. **Latest dependencies only.** The floor is Python 3.13, LangGraph 1.3,
    aiosqlite 0.22 — the versions the code is written against, with no
    version-spanning accommodations. The datetime parameters bind as ISO
    strings everywhere (`store.update_run` seeded a raw `datetime` through
    the deprecated default adapter — the source of 347 test warnings), and
    pydantic v2 discriminated unions replace hand-rolled status branching.

## Consequences

- Checkpoints, event streams, and interrupt rows written before this ADR do
  not load: a run paused mid-flight across an upgrade is cancelled by the
  upgrade, and the eligibility/store logic only matches the new kinds. This is
  the deliberate trade.
- The frontend's `types.ts` mirrors the closed kind set with discriminated
  payload types (`ClarifyPayload`, `EscalationPayload`, `PlanConfirmPayload`,
  `PrReviewPayload`), read defensively so an older row can never break a card.
- The escalation's conflicts origin renders on the Escalate card directly from
  its own events — the cosmetic wart of a `conflicts` phase id that no
  timeline node owned is gone with the inference layer that papered over it.
- The env names `OPENFACTORY_CODER_MODEL`, `OPENFACTORY_ZEN_CODER_MODEL`,
  `OPENFACTORY_OPENAI_CODER_MODEL`, `OPENFACTORY_STATIC_CHECK_COMMAND`, and
  `OPENFACTORY_CHECKS_AUTO` no longer exist; `.env.example` documents the
  replacements.
