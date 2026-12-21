// The pipeline shapes the cockpit renders. They mirror the backend graphs
// (`openfactory.automation.graph` and `openfactory.automation.plan`) node for
// node and edge for edge — every loop, skip, and decision included — so a
// human can reason about where a run stands and where it can still go.
//
// Layout model: `rows` is the vertical spine. A row carries one rail node (the
// happy path) and may additionally carry one side node in the right gutter (a
// conditional pause such as Clarify or Escalate). A row with `id: null` is a
// spacer that exists only to give a side node room between two rail rows.
// Edges on the spine are `rail`; everything else is a `curve` drawn through
// the gutter, labeled with the condition under which it is taken.
//
// `derivePipeline` folds the run's event stream into per-node states, a
// traversal timestamp per edge, and short status lines. Everything the graph
// renders comes from that fold — the component itself stays presentational.

import { truncate } from "./format";
import type { Run, RunEvent, RunWorkflow } from "./types";

export type PhaseState =
  | "pending" // not reached yet
  | "active" // executing right now
  | "waiting" // paused for the human
  | "done" // finished cleanly
  | "error" // failed (a gate, an agent round, the run)
  | "skipped" // deterministically not applicable
  | "cancelled"; // started, then the run was stopped

export interface PhaseNodeSpec {
  id: string;
  label: string;
  /** One muted line explaining what happens here. */
  hint: string;
}

export interface PhaseEdgeSpec {
  id: string;
  from: string;
  to: string;
  /** The condition under which this transition is taken. */
  condition?: string;
  /** rail = the forward spine; curve = a connector through the gutter. */
  kind: "rail" | "curve";
  /**
   * Curves whose source is a rail node can show their condition as a tiny
   * label stacked in the gutter beside that row. Curves from side nodes
   * leave the condition to the side node's own hint.
   */
  labeled?: boolean;
}

export interface PipelineRow {
  /** Rail node shown on the spine, or null for a spacer row. */
  id: string | null;
  /** Side node rendered in this row's gutter cell. */
  side?: string;
}

export interface PipelineSpec {
  workflow: RunWorkflow;
  nodes: PhaseNodeSpec[];
  rows: PipelineRow[];
  edges: PhaseEdgeSpec[];
}

export interface PhaseRuntime {
  state: PhaseState;
  /** Event id of the last change; drives the fading trail. */
  at: number;
  /** Short status line rendered beside the label. */
  meta: string;
}

export interface PipelineRuntime {
  phases: Record<string, PhaseRuntime>;
  /** Edge id → event id of its latest traversal (0 = never taken). */
  edges: Record<string, number>;
  /** The node the run's attention is on right now, if any. */
  focus: string | null;
  /** Highest relevant event id — the reference point for fading. */
  latest: number;
  /**
   * While a role-tagged clarify parks the run: the node its answer
   * returns to (`return_to`), so the Clarify card discloses the return
   * edge the run will actually take instead of every possible one.
   */
  clarifyReturnTo: string | null;
}

const IMPLEMENT: PipelineSpec = {
  workflow: "implement",
  nodes: [
    { id: "prepare", label: "Prepare", hint: "clone the repo, gather context" },
    {
      id: "draft",
      label: "Draft",
      hint: "the drafter plans the change — read-only",
    },
    {
      id: "tester",
      label: "Tester",
      hint: "the tester writes tests to falsify the plan — before any code",
    },
    { id: "code", label: "Code", hint: "the agent implements the plan" },
    {
      id: "clarify",
      label: "Clarify",
      hint: "a question from the drafter, the tester, the coder, or the reviewer — your answer returns to whoever asked",
    },
    { id: "commit", label: "Commit", hint: "one commit for the whole run" },
    { id: "rebase", label: "Rebase", hint: "move it onto the latest base" },
    { id: "checks", label: "Checks", hint: "pre-commit gate" },
    {
      id: "escalation",
      label: "Escalate",
      hint: "a gate or the reviewer keeps failing — continue the relay or cancel the run",
    },
    { id: "tests", label: "Tests", hint: "pre-push gate" },
    {
      id: "agent_review",
      label: "Agent Review",
      hint: "the reviewer judges the diff against the prompt — approval publishes",
    },
    { id: "publish", label: "Publish", hint: "open the pull request" },
    {
      id: "pr_review",
      label: "PR Review",
      hint: "you approve, reject, or leave it open",
    },
    {
      id: "merge",
      label: "Merge",
      hint: "merged, closed, or left open — per your review",
    },
    { id: "done", label: "Done", hint: "run complete" },
  ],
  rows: [
    { id: "prepare" },
    { id: "draft" },
    { id: "tester" },
    { id: "code", side: "clarify" },
    { id: "commit" },
    { id: "rebase" },
    { id: "checks" },
    { id: null, side: "escalation" },
    { id: "tests" },
    { id: "agent_review" },
    { id: "publish" },
    { id: "pr_review" },
    { id: "merge" },
    { id: "done" },
  ],
  edges: [
    // The happy path, spine top to bottom.
    { id: "prepare-draft", from: "prepare", to: "draft", kind: "rail" },
    {
      id: "draft-tester",
      from: "draft",
      to: "tester",
      kind: "rail",
      condition: "plan drafted",
    },
    {
      id: "tester-code",
      from: "tester",
      to: "code",
      kind: "rail",
      condition: "tests ready",
    },
    {
      id: "code-commit",
      from: "code",
      to: "commit",
      kind: "rail",
      condition: "no open question",
    },
    { id: "commit-rebase", from: "commit", to: "rebase", kind: "rail" },
    { id: "rebase-checks", from: "rebase", to: "checks", kind: "rail" },
    {
      id: "checks-tests",
      from: "checks",
      to: "tests",
      kind: "rail",
      condition: "checks pass",
    },
    {
      id: "tests-agent_review",
      from: "tests",
      to: "agent_review",
      kind: "rail",
      condition: "tests pass",
    },
    {
      id: "agent_review-publish",
      from: "agent_review",
      to: "publish",
      kind: "rail",
      condition: "approved",
    },
    {
      id: "publish-pr_review",
      from: "publish",
      to: "pr_review",
      kind: "rail",
    },
    {
      id: "pr_review-merge",
      from: "pr_review",
      to: "merge",
      kind: "rail",
    },
    { id: "merge-done", from: "merge", to: "done", kind: "rail" },
    // Every other transition, drawn through the gutter.
    {
      id: "draft-clarify",
      from: "draft",
      to: "clarify",
      kind: "curve",
      condition: "drafter asks",
    },
    {
      id: "clarify-draft",
      from: "clarify",
      to: "draft",
      kind: "curve",
      condition: "answered → the drafter",
    },
    {
      id: "tester-clarify",
      from: "tester",
      to: "clarify",
      kind: "curve",
      condition: "tester asks",
    },
    {
      id: "clarify-tester",
      from: "clarify",
      to: "tester",
      kind: "curve",
      condition: "answered → the tester",
    },
    {
      id: "code-clarify",
      from: "code",
      to: "clarify",
      kind: "curve",
      condition: "coder asks",
    },
    {
      id: "clarify-code",
      from: "clarify",
      to: "code",
      kind: "curve",
      condition: "answered → the coder",
    },
    {
      id: "agent_review-clarify",
      from: "agent_review",
      to: "clarify",
      kind: "curve",
      condition: "reviewer asks",
    },
    {
      id: "clarify-agent_review",
      from: "clarify",
      to: "agent_review",
      kind: "curve",
      condition: "answered → the reviewer",
    },
    {
      id: "checks-code",
      from: "checks",
      to: "code",
      kind: "curve",
      condition: "fails → fix round",
      labeled: true,
    },
    {
      id: "tests-code",
      from: "tests",
      to: "code",
      kind: "curve",
      condition: "fails → fix round",
      labeled: true,
    },
    {
      id: "checks-escalation",
      from: "checks",
      to: "escalation",
      kind: "curve",
      condition: "fails ×N",
      labeled: true,
    },
    {
      id: "tests-escalation",
      from: "tests",
      to: "escalation",
      kind: "curve",
      condition: "fails ×N",
      labeled: true,
    },
    // Repeated rejections reach the same decision the gates' repeated
    // failures do: the reviewer's verdict counts on the gates' own
    // counter, so the threshold bounds its loop exactly as it bounds
    // a gate's.
    {
      id: "agent_review-escalation",
      from: "agent_review",
      to: "escalation",
      kind: "curve",
      condition: "rejected ×N",
      labeled: true,
    },
    {
      id: "escalation-code",
      from: "escalation",
      to: "code",
      kind: "curve",
      condition: "continue",
    },
    // A rejection re-enters only the agents its feedback selected, at their
    // own nodes — the same nodes a clarification answer returns each role
    // to. The rail edges between them carry the rest of the relay.
    {
      id: "agent_review-draft",
      from: "agent_review",
      to: "draft",
      kind: "curve",
      condition: "rejected → re-plan",
      labeled: true,
    },
    {
      id: "agent_review-tester",
      from: "agent_review",
      to: "tester",
      kind: "curve",
      condition: "rejected → retest",
      labeled: true,
    },
    {
      id: "agent_review-code",
      from: "agent_review",
      to: "code",
      kind: "curve",
      condition: "rejected → recode",
      labeled: true,
    },
    {
      id: "agent_review-done",
      from: "agent_review",
      to: "done",
      kind: "curve",
      condition: "no pull requests",
      labeled: true,
    },
    {
      id: "pr_review-done",
      from: "pr_review",
      to: "done",
      kind: "curve",
      condition: "no PR opened",
      labeled: true,
    },
  ],
};

const PLAN: PipelineSpec = {
  workflow: "plan",
  nodes: [
    { id: "prepare", label: "Prepare", hint: "clone the repo, gather context" },
    { id: "interview", label: "Interview", hint: "the planner refines the idea" },
    {
      id: "clarify",
      label: "Clarify",
      hint: "a question or your revision notes — both return to Interview",
    },
    { id: "confirm", label: "Confirm", hint: "you approve the plan" },
    { id: "file", label: "File", hint: "issues land on the tracker" },
    { id: "done", label: "Done", hint: "run complete" },
  ],
  rows: [
    { id: "prepare" },
    { id: "interview", side: "clarify" },
    { id: "confirm" },
    { id: "file" },
    { id: "done" },
  ],
  edges: [
    { id: "prepare-interview", from: "prepare", to: "interview", kind: "rail" },
    {
      id: "interview-confirm",
      from: "interview",
      to: "confirm",
      kind: "rail",
      condition: "plan proposed",
    },
    {
      id: "confirm-file",
      from: "confirm",
      to: "file",
      kind: "rail",
      condition: "file the issues",
    },
    { id: "file-done", from: "file", to: "done", kind: "rail" },
    {
      id: "interview-clarify",
      from: "interview",
      to: "clarify",
      kind: "curve",
      condition: "planner asks",
    },
    {
      id: "clarify-interview",
      from: "clarify",
      to: "interview",
      kind: "curve",
      condition: "answered",
    },
    {
      id: "confirm-clarify",
      from: "confirm",
      to: "clarify",
      kind: "curve",
      condition: "keep refining",
      labeled: true,
    },
  ],
};

const PIPELINES: Record<RunWorkflow, PipelineSpec> = {
  implement: IMPLEMENT,
  plan: PLAN,
};

export function pipelineFor(workflow: RunWorkflow | undefined): PipelineSpec {
  return PIPELINES[workflow ?? "implement"];
}

export function nodeById(spec: PipelineSpec, id: string): PhaseNodeSpec | undefined {
  return spec.nodes.find((node) => node.id === id);
}

export function sideNodeIds(spec: PipelineSpec): Set<string> {
  const side = new Set<string>();
  for (const row of spec.rows) if (row.side) side.add(row.side);
  return side;
}

/** How brightly a trail mark glows, newest brightest and history fading. */
export function trailAlpha(at: number, latest: number): number {
  if (!at) return 0.55;
  const age = Math.max(0, latest - at);
  if (age <= 0) return 1;
  if (age <= 2) return 0.85;
  if (age <= 6) return 0.7;
  return 0.55;
}

// ---------------------------------------------------------------------------
// Folding the event stream into pipeline state.

interface PhaseEventRecord {
  at: number;
  message: string;
  data: Record<string, unknown>;
}

interface InterruptNote {
  id: string;
  kind: string;
  payload: Record<string, unknown>;
  at: number;
  answeredAt: number;
  /** The exact choice the human picked, when answered. */
  response: string | null;
  /** True for the implement workflow's escalation decision. */
  escalation: boolean;
}

function stringOf(data: Record<string, unknown>, key: string): string | null {
  const value = data[key];
  return typeof value === "string" ? value : null;
}

/**
 * Whether a `graph_decision` payload is the implement workflow's
 * escalation. `origin` names it — a failing gate (`checks` | `tests`) or
 * the reviewer whose rejections reached the threshold — while older
 * records carry only the failing gate's `stage`. The plan workflow's
 * confirm decision carries neither.
 */
export function isEscalationPayload(
  payload: Record<string, unknown> | null | undefined,
): boolean {
  return typeof payload?.origin === "string" || typeof payload?.stage === "string";
}

// The nodes an escalation decision lands under: its phase events carry
// the failing loop's phase id — a gate, or the agent review the reviewer
// rejected from — so those nodes' own results must be kept apart from
// the decision that pauses on top of them.
const ESCALATABLE = new Set(["checks", "tests", "agent_review"]);

/** The state a node's own finish record leaves it in. */
function classifyFinish(record: PhaseEventRecord): PhaseState {
  if (record.data.skipped === true) return "skipped";
  if (record.data.passed === false) return "error";
  return "done";
}

function isPipelineEvent(event: RunEvent): boolean {
  return (
    event.type === "phase.started" ||
    event.type === "phase.finished" ||
    event.type === "interrupt.created" ||
    event.type === "interrupt.answered"
  );
}

/** The node a pending interrupt parks the run on, with its status line. */
function waitingTarget(
  note: InterruptNote,
  known: Record<string, PhaseRuntime>,
): { id: string; meta: string } | null {
  // Both question kinds park on the one Clarify card: the role-tagged
  // `clarify` (the implement workflow) and the planner's
  // `agent_question`. Whichever role asked, the answer returns there.
  if ((note.kind === "clarify" || note.kind === "agent_question") && "clarify" in known) {
    return { id: "clarify", meta: "waiting for your answer" };
  }
  if (note.kind === "pr_review" && "pr_review" in known) {
    return { id: "pr_review", meta: "approve · reject · leave open" };
  }
  if (note.kind === "graph_decision") {
    if (isEscalationPayload(note.payload) && "escalation" in known) {
      return { id: "escalation", meta: "continue or cancel" };
    }
    if ("confirm" in known) {
      return { id: "confirm", meta: "file the issues or refine" };
    }
  }
  return null;
}

function skippedMeta(id: string, run: Run | undefined): string {
  if (id === "clarify") return "no question";
  if (id === "escalation") return "gates held";
  if (id === "publish" || id === "pr_review" || id === "merge") {
    return run?.pr_number ? "not reached" : "no pull request";
  }
  return "not reached";
}

export function derivePipeline(
  spec: PipelineSpec,
  events: RunEvent[],
  run: Run | undefined,
): PipelineRuntime {
  const phases: Record<string, PhaseRuntime> = {};
  for (const node of spec.nodes) phases[node.id] = { state: "pending", at: 0, meta: "" };
  const edges: Record<string, number> = {};
  for (const edge of spec.edges) edges[edge.id] = 0;

  const visits: { phase: string; at: number }[] = [];
  const started: Record<string, PhaseEventRecord> = {};
  // Any finish per phase — including escalation decisions, which land under
  // the failing loop's phase id (a gate, or the agent review the reviewer
  // rejected from) and supersede the escalation's own started.
  const finished: Record<string, PhaseEventRecord> = {};
  // The escalatable nodes' own results, decisions excluded.
  const gateResult: Record<string, PhaseEventRecord> = {};
  const counts: Record<string, number> = {};
  const interrupts: InterruptNote[] = [];
  let latest = 0;

  for (const event of events) {
    if (!isPipelineEvent(event)) continue;
    latest = Math.max(latest, event.id);

    if (event.type === "phase.started" || event.type === "phase.finished") {
      const phase = stringOf(event.data, "phase");
      if (!phase || !(phase in phases)) continue;
      const record: PhaseEventRecord = {
        at: event.id,
        message: event.message ?? "",
        data: event.data,
      };
      if (event.type === "phase.started") {
        counts[phase] = (counts[phase] ?? 0) + 1;
        started[phase] = record;
        visits.push({ phase, at: event.id });
      } else {
        finished[phase] = record;
        if (ESCALATABLE.has(phase) && typeof event.data.decision !== "string") {
          // A decision finish completes the Escalate pause, not the
          // failing node's own result.
          gateResult[phase] = record;
        }
      }
      continue;
    }

    if (event.type === "interrupt.created") {
      const raw = event.data.interrupt;
      if (!raw || typeof raw !== "object") continue;
      const note = raw as Record<string, unknown>;
      const id = typeof note.id === "string" ? note.id : String(note.id ?? event.id);
      const kind = typeof note.kind === "string" ? note.kind : "agent_question";
      const payload =
        note.payload && typeof note.payload === "object"
          ? (note.payload as Record<string, unknown>)
          : {};
      const escalation = kind === "graph_decision" && isEscalationPayload(payload);
      interrupts.push({ id, kind, payload, at: event.id, answeredAt: 0, response: null, escalation });
      // Escalation is a real graph node but emits its phase events under the
      // failing loop's phase id — a gate's, or the agent review the
      // reviewer rejected from; the decision interrupt is its own marker.
      if (escalation && "escalation" in phases) {
        visits.push({ phase: "escalation", at: event.id });
      }
      continue;
    }

    // interrupt.answered
    const id = stringOf(event.data, "interrupt_id");
    if (!id) continue;
    const response = stringOf(event.data, "response");
    for (let index = interrupts.length - 1; index >= 0; index--) {
      if (interrupts[index].id === id) {
        interrupts[index].answeredAt = event.id;
        interrupts[index].response = response;
        break;
      }
    }
  }

  // Node states from the last phase event per node.
  for (const node of spec.nodes) {
    const id = node.id;
    const start = started[id];
    const lastFinish = finished[id];
    // The nodes an escalation can land on keep their own outcome even
    // when a decision finish lands under their phase id afterwards.
    const result = ESCALATABLE.has(id) ? gateResult[id] ?? lastFinish : lastFinish;
    if (start && (!lastFinish || lastFinish.at < start.at)) {
      const round = (counts[id] ?? 1) > 1 ? `round ${counts[id]} · ` : "";
      phases[id] = {
        state: "active",
        at: start.at,
        meta: truncate(round + start.message, 34),
      };
    } else if (result) {
      phases[id] = { state: classifyFinish(result), at: result.at, meta: truncate(result.message, 34) };
    }
  }

  // Edge traversals: each node entry emits a phase.started, so consecutive
  // visits are exactly the edges the run actually took.
  for (let index = 1; index < visits.length; index++) {
    const key = `${visits[index - 1].phase}-${visits[index].phase}`;
    if (key in edges) edges[key] = visits[index].at;
  }

  // Escalation: its interrupt is the pause, and what follows tells the outcome.
  const escalationNote = [...interrupts].reverse().find((note) => note.escalation);
  if (escalationNote && "escalation" in phases) {
    const movedOn = visits.some(
      (visit) => visit.at > escalationNote.at && visit.phase !== "escalation",
    );
    // The failing loop's trailing "Waiting for a decision" started
    // belongs to the escalation pause, not to the failing node itself:
    // keep the node at its own outcome. `origin` names the loop; older
    // records carry only the failing gate's `stage`.
    const failingNode = () => {
      const origin = escalationNote.payload.origin;
      const node =
        origin === "reviewer"
          ? "agent_review"
          : origin === "checks" || origin === "tests"
            ? origin
            : escalationNote.payload.stage === "prepush"
              ? "tests"
              : "checks";
      const finish = gateResult[node] ?? finished[node];
      if (finish && started[node] && finish.at < started[node].at && node in phases) {
        phases[node] = {
          state: classifyFinish(finish),
          at: finish.at,
          meta: truncate(finish.message, 34),
        };
      }
    };
    if (!escalationNote.answeredAt && !escalationNote.response) {
      // Parked. (A run stopped while parked is converted by the status
      // overrides below; an unanswered escalation interrupt always means the
      // graph is waiting on this card, whatever a stale run status says.)
      phases.escalation = { state: "waiting", at: escalationNote.at, meta: "continue or cancel" };
      failingNode();
    } else if (movedOn || escalationNote.response === "Continue") {
      phases.escalation = {
        state: "done",
        at: escalationNote.answeredAt || escalationNote.at,
        meta: "continued",
      };
    } else if (escalationNote.answeredAt) {
      phases.escalation = { state: "cancelled", at: escalationNote.answeredAt, meta: "cancelled" };
      failingNode();
    }
  }

  // A pending interrupt parks the run on its node.
  const pendingNote = [...interrupts].reverse().find((note) => !note.answeredAt);
  let clarifyReturnTo: string | null = null;
  if (pendingNote) {
    const target = waitingTarget(pendingNote, phases);
    if (target) {
      phases[target.id] = { state: "waiting", at: pendingNote.at, meta: target.meta };
    }
    // The role-tagged clarify carries its own routing: whoever asked gets
    // the answer, so the card's return edge follows `return_to`.
    if (pendingNote.kind === "clarify" && typeof pendingNote.payload.return_to === "string") {
      clarifyReturnTo = pendingNote.payload.return_to;
    }
  }

  // Run-level overrides — the store's status is the source of truth for how
  // the run as a whole ended, and it can land a moment before the last
  // phase event streams in.
  const status = run?.status;
  if (status === "queued") {
    for (const node of spec.nodes) phases[node.id] = { state: "pending", at: 0, meta: "" };
  } else if (status === "succeeded") {
    for (const node of spec.nodes) {
      const runtime = phases[node.id];
      if (runtime.state === "active" || runtime.state === "waiting") {
        phases[node.id] = { ...runtime, state: "done" };
      } else if (runtime.state === "pending") {
        phases[node.id] = { state: "skipped", at: 0, meta: skippedMeta(node.id, run) };
      }
    }
  } else if (status === "failed" || status === "cancelled") {
    for (const node of spec.nodes) {
      const runtime = phases[node.id];
      if (runtime.state === "active") {
        phases[node.id] = {
          state: status === "failed" ? "error" : "cancelled",
          at: runtime.at,
          meta: status === "failed" ? "failed here" : "cancelled here",
        };
      } else if (runtime.state === "waiting") {
        phases[node.id] = { state: "cancelled", at: runtime.at, meta: "cancelled" };
      }
    }
  } else if (status === "running" && visits.length === 0 && "prepare" in phases) {
    // Claimed but nothing streamed yet — show where every run begins instead
    // of a blank pipeline.
    phases.prepare = { state: "active", at: 0, meta: "starting" };
  }

  // Where the run's attention is right now.
  let focus: string | null = null;
  for (const node of spec.nodes) {
    if (phases[node.id].state === "waiting") focus = node.id;
  }
  if (!focus) {
    for (const node of spec.nodes) {
      if (phases[node.id].state === "active") focus = node.id;
    }
  }
  if (!focus && status === "failed") {
    for (const node of spec.nodes) {
      if (phases[node.id].state === "error") focus = node.id;
    }
  }

  return { phases, edges, focus, latest, clarifyReturnTo };
}

/** The events the pipeline state depends on, oldest first. */
export function pipelineEvents(events: RunEvent[]): RunEvent[] {
  return events.filter(isPipelineEvent).sort((a, b) => a.id - b.id);
}
