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
    { id: "prepare", label: "Prepare", hint: "get a fresh copy of the repository" },
    {
      id: "orchestrator",
      label: "Orchestrator",
      hint: "leads the run: decides who works next and when the change is ready",
    },
    {
      id: "tester",
      label: "Tester",
      hint: "writes the tests that prove the change works, before it exists",
    },
    {
      id: "implementer",
      label: "Implementer",
      hint: "writes the code, then reports back",
    },
    {
      id: "clarify",
      label: "Clarify",
      hint: "an agent has a question — your answer goes back to whoever asked",
    },
    {
      id: "commit",
      label: "Commit",
      hint: "save the change as one commit",
    },
    { id: "rebase", label: "Rebase", hint: "combine it with the latest version of the main branch" },
    { id: "checks", label: "Checks", hint: "run the repository's checks" },
    { id: "quality", label: "Quality", hint: "check the code for complexity and duplication" },
    {
      id: "escalation",
      label: "Escalate",
      hint: "the run needs a decision from you to go on",
    },
    { id: "tests", label: "Tests", hint: "run the repository's tests" },
    {
      id: "implementation_reviewer",
      label: "Implementation reviewer",
      hint: "reviews the change before you do",
    },
    { id: "publish", label: "Publish", hint: "open the pull request" },
    {
      id: "pr_review",
      label: "Your review",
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
    { id: "orchestrator" },
    { id: "tester" },
    { id: "implementer", side: "clarify" },
    { id: "commit" },
    { id: "rebase" },
    { id: "checks" },
    { id: "quality" },
    { id: null, side: "escalation" },
    { id: "tests" },
    { id: "implementation_reviewer" },
    { id: "publish" },
    { id: "pr_review" },
    { id: "merge" },
    { id: "done" },
  ],
  edges: [
    // The happy path, spine top to bottom.
    { id: "prepare-orchestrator", from: "prepare", to: "orchestrator", kind: "rail" },
    {
      id: "orchestrator-tester",
      from: "orchestrator",
      to: "tester",
      kind: "rail",
      condition: "delegates to tester",
    },
    {
      id: "orchestrator-commit",
      from: "orchestrator",
      to: "commit",
      kind: "rail",
      condition: "delegates to commit",
    },
    { id: "commit-rebase", from: "commit", to: "rebase", kind: "rail" },
    { id: "rebase-checks", from: "rebase", to: "checks", kind: "rail" },
    {
      id: "checks-quality",
      from: "checks",
      to: "quality",
      kind: "rail",
      condition: "checks pass",
    },
    {
      id: "quality-tests",
      from: "quality",
      to: "tests",
      kind: "rail",
      condition: "quality passes",
    },
    {
      id: "tests-implementation_reviewer",
      from: "tests",
      to: "implementation_reviewer",
      kind: "rail",
      condition: "tests pass",
    },
    {
      id: "implementation_reviewer-publish",
      from: "implementation_reviewer",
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
    // Both delegates always report back to the orchestrator: the result of
    // each round is what the hub decides the next step from.
    {
      id: "tester-orchestrator",
      from: "tester",
      to: "orchestrator",
      kind: "curve",
      condition: "result returns",
      labeled: true,
    },
    {
      id: "implementer-orchestrator",
      from: "implementer",
      to: "orchestrator",
      kind: "curve",
      condition: "result returns",
      labeled: true,
    },
    {
      id: "orchestrator-implementer",
      from: "orchestrator",
      to: "implementer",
      kind: "curve",
      condition: "delegates to implementer",
      labeled: true,
    },
    {
      id: "orchestrator-clarify",
      from: "orchestrator",
      to: "clarify",
      kind: "curve",
      condition: "orchestrator asks",
    },
    {
      id: "clarify-orchestrator",
      from: "clarify",
      to: "orchestrator",
      kind: "curve",
      condition: "answered → the orchestrator",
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
      id: "implementer-clarify",
      from: "implementer",
      to: "clarify",
      kind: "curve",
      condition: "implementer asks",
    },
    {
      id: "clarify-implementer",
      from: "clarify",
      to: "implementer",
      kind: "curve",
      condition: "answered → the implementer",
    },
    {
      id: "implementation_reviewer-clarify",
      from: "implementation_reviewer",
      to: "clarify",
      kind: "curve",
      condition: "implementation reviewer asks",
    },
    {
      id: "clarify-implementation_reviewer",
      from: "clarify",
      to: "implementation_reviewer",
      kind: "curve",
      condition: "answered → the implementation reviewer",
    },
    // A conflict or failed gate reaches the orchestrator, which chooses
    // the delegate for the next round; a delegate resolving the conflict
    // continues the rebase.
    {
      id: "rebase-orchestrator",
      from: "rebase",
      to: "orchestrator",
      kind: "curve",
      condition: "conflict → route back",
      labeled: true,
    },
    {
      id: "tester-rebase",
      from: "tester",
      to: "rebase",
      kind: "curve",
      condition: "conflict → continue rebase",
      labeled: true,
    },
    {
      id: "implementer-rebase",
      from: "implementer",
      to: "rebase",
      kind: "curve",
      condition: "conflict → continue rebase",
      labeled: true,
    },
    {
      id: "checks-orchestrator",
      from: "checks",
      to: "orchestrator",
      kind: "curve",
      condition: "fails → route back",
      labeled: true,
    },
    {
      id: "quality-orchestrator",
      from: "quality",
      to: "orchestrator",
      kind: "curve",
      condition: "fails → route back",
      labeled: true,
    },
    {
      id: "quality-escalation",
      from: "quality",
      to: "escalation",
      kind: "curve",
      condition: "fails ×N",
      labeled: true,
    },
    {
      id: "tests-orchestrator",
      from: "tests",
      to: "orchestrator",
      kind: "curve",
      condition: "fails → route back",
      labeled: true,
    },
    {
      id: "rebase-escalation",
      from: "rebase",
      to: "escalation",
      kind: "curve",
      condition: "conflicts ×N",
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
    // failures and rebase conflicts do: every automatic loop-back counts
    // on one `attempts` counter, so one threshold bounds them all.
    {
      id: "implementation_reviewer-escalation",
      from: "implementation_reviewer",
      to: "escalation",
      kind: "curve",
      condition: "rejected ×N",
      labeled: true,
    },
    // The relay's own bound: too many rounds of one delegate without a
    // commit decision ask the human instead of looping forever.
    {
      id: "tester-escalation",
      from: "tester",
      to: "escalation",
      kind: "curve",
      condition: "rounds ×N",
      labeled: true,
    },
    {
      id: "implementer-escalation",
      from: "implementer",
      to: "escalation",
      kind: "curve",
      condition: "rounds ×N",
      labeled: true,
    },
    {
      id: "escalation-orchestrator",
      from: "escalation",
      to: "orchestrator",
      kind: "curve",
      condition: "continue",
    },
    {
      id: "escalation-rebase",
      from: "escalation",
      to: "rebase",
      kind: "curve",
      condition: "try again",
    },
    // A rejection loops back to the orchestrator, which decides which
    // delegate — tester, implementer, or both — addresses it.
    {
      id: "implementation_reviewer-orchestrator",
      from: "implementation_reviewer",
      to: "orchestrator",
      kind: "curve",
      condition: "rejected → route back",
      labeled: true,
    },
    {
      id: "implementation_reviewer-done",
      from: "implementation_reviewer",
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
    { id: "prepare", label: "Prepare", hint: "get a fresh copy of the repository" },
    { id: "interview", label: "Interview", hint: "the planner refines the idea with you" },
    {
      id: "clarify",
      label: "Clarify",
      hint: "a question or your revision notes — both return to Interview",
    },
    { id: "plan_reviewer", label: "Plan reviewer", hint: "checks the plan is ready" },
    { id: "escalation", label: "Escalation", hint: "you decide when the review fails" },
    { id: "confirm", label: "Confirm", hint: "you approve the plan" },
    { id: "file", label: "File", hint: "create the issues on GitHub" },
    { id: "done", label: "Done", hint: "run complete" },
  ],
  rows: [
    { id: "prepare" },
    { id: "interview", side: "clarify" },
    { id: "plan_reviewer", side: "escalation" },
    { id: "confirm" },
    { id: "file" },
    { id: "done" },
  ],
  edges: [
    { id: "prepare-interview", from: "prepare", to: "interview", kind: "rail" },
    {
      id: "interview-plan_reviewer",
      from: "interview",
      to: "plan_reviewer",
      kind: "rail",
      condition: "plan proposed",
    },
    {
      id: "plan_reviewer-confirm",
      from: "plan_reviewer",
      to: "confirm",
      kind: "rail",
      condition: "approved",
    },
    {
      id: "plan_reviewer-interview",
      from: "plan_reviewer",
      to: "interview",
      kind: "curve",
      condition: "rejected",
      labeled: true,
    },
    {
      id: "plan_reviewer-escalation",
      from: "plan_reviewer",
      to: "escalation",
      kind: "curve",
      condition: "review fails",
    },
    {
      id: "escalation-interview",
      from: "escalation",
      to: "interview",
      kind: "curve",
      condition: "continue after rejections",
    },
    {
      id: "escalation-plan_reviewer",
      from: "escalation",
      to: "plan_reviewer",
      kind: "curve",
      condition: "continue",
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
      id: "plan_reviewer-clarify",
      from: "plan_reviewer",
      to: "clarify",
      kind: "curve",
      condition: "needs an answer",
    },
    {
      id: "clarify-plan_reviewer",
      from: "clarify",
      to: "plan_reviewer",
      kind: "curve",
      condition: "back to the review",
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

// Both question kinds park on the one Clarify card: the role-tagged
// `clarify` (the implement workflow) and the planner's `agent_question`.
// Whichever role asked, the answer returns there.
const WAITING_TARGETS = new Map<string, { id: string; meta: string }>([
  ["clarify", { id: "clarify", meta: "waiting for your answer" }],
  ["agent_question", { id: "clarify", meta: "waiting for your answer" }],
  ["blocked", { id: "clarify", meta: "waiting for an AI account" }],
  ["pr_review", { id: "pr_review", meta: "approve · reject · leave open" }],
  ["escalation", { id: "escalation", meta: "waiting for your decision" }],
  ["plan_confirm", { id: "confirm", meta: "file the issues or refine" }],
]);

/** The node a pending interrupt parks the run on, with its status line. */
function waitingTarget(
  note: InterruptNote,
  known: Record<string, PhaseRuntime>,
): { id: string; meta: string } | null {
  const target = WAITING_TARGETS.get(note.kind);
  return target && target.id in known ? target : null;
}

function skippedMeta(id: string, run: Run | undefined): string {
  if (id === "clarify") return "no question";
  if (id === "escalation") return "not needed";
  if (id === "publish" || id === "pr_review" || id === "merge") {
    return run?.pr_number ? "not reached" : "no pull request";
  }
  return "not reached";
}

/** What the event stream recorded, before it is read as node states. */
interface EventFold {
  visits: { phase: string; at: number }[];
  started: Record<string, PhaseEventRecord>;
  /** Any finish per phase. */
  finished: Record<string, PhaseEventRecord>;
  counts: Record<string, number>;
  interrupts: InterruptNote[];
  latest: number;
}

function recordPhaseEvent(
  fold: EventFold,
  event: RunEvent,
  known: Record<string, PhaseRuntime>,
): void {
  const phase = stringOf(event.data, "phase");
  if (!phase || !(phase in known)) return;
  const record: PhaseEventRecord = {
    at: event.id,
    message: event.message ?? "",
    data: event.data,
  };
  if (event.type !== "phase.started") {
    fold.finished[phase] = record;
    return;
  }
  fold.counts[phase] = (fold.counts[phase] ?? 0) + 1;
  fold.started[phase] = record;
  fold.visits.push({ phase, at: event.id });
}

function objectOf(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
}

function noteId(value: unknown, eventId: number): string {
  return typeof value === "string" || typeof value === "number" ? String(value) : String(eventId);
}

function recordInterrupt(fold: EventFold, event: RunEvent): void {
  const note = objectOf(event.data.interrupt);
  if (!note) return;
  const kind = stringOf(note, "kind") ?? "agent_question";
  fold.interrupts.push({
    id: noteId(note.id, event.id),
    kind,
    payload: objectOf(note.payload) ?? {},
    at: event.id,
    answeredAt: 0,
    response: null,
    // The interrupt kinds are closed: the escalation and the plan confirm
    // are their own kinds, never sniffed out of a payload.
    escalation: kind === "escalation",
  });
}

function recordAnswer(fold: EventFold, event: RunEvent): void {
  const id = stringOf(event.data, "interrupt_id");
  if (!id) return;
  const note = [...fold.interrupts].reverse().find((item) => item.id === id);
  if (!note) return;
  note.answeredAt = event.id;
  note.response = stringOf(event.data, "response");
}

function foldEvents(events: RunEvent[], known: Record<string, PhaseRuntime>): EventFold {
  const fold: EventFold = {
    visits: [],
    started: {},
    finished: {},
    counts: {},
    interrupts: [],
    latest: 0,
  };
  for (const event of events.filter(isPipelineEvent)) {
    fold.latest = Math.max(fold.latest, event.id);
    if (event.type === "interrupt.created") recordInterrupt(fold, event);
    else if (event.type === "interrupt.answered") recordAnswer(fold, event);
    else recordPhaseEvent(fold, event, known);
  }
  return fold;
}

/** A node's state from its last phase event, if it has one. */
function nodeRuntime(fold: EventFold, id: string): PhaseRuntime | null {
  const start = fold.started[id];
  const lastFinish = fold.finished[id];
  if (start && (!lastFinish || lastFinish.at < start.at)) {
    const round = (fold.counts[id] ?? 1) > 1 ? `round ${fold.counts[id]} · ` : "";
    return { state: "active", at: start.at, meta: truncate(round + start.message, 34) };
  }
  if (!lastFinish) return null;
  return {
    state: classifyFinish(lastFinish),
    at: lastFinish.at,
    meta: truncate(lastFinish.message, 34),
  };
}

// Each node entry emits a phase.started, so consecutive visits are exactly
// the edges the run actually took.
function traversedEdges(spec: PipelineSpec, visits: EventFold["visits"]): Record<string, number> {
  const edges: Record<string, number> = {};
  for (const edge of spec.edges) edges[edge.id] = 0;
  for (let index = 1; index < visits.length; index++) {
    const key = `${visits[index - 1].phase}-${visits[index].phase}`;
    if (key in edges) edges[key] = visits[index].at;
  }
  return edges;
}

/** Parks the run on a pending interrupt's node; returns its clarify return target. */
function parkOnInterrupt(
  phases: Record<string, PhaseRuntime>,
  interrupts: InterruptNote[],
): string | null {
  const note = [...interrupts].reverse().find((item) => !item.answeredAt);
  if (!note) return null;
  const target = waitingTarget(note, phases);
  if (target) {
    phases[target.id] = { state: "waiting", at: note.at, meta: target.meta };
  }
  // The role-tagged clarify carries its own routing: whoever asked gets
  // the answer, so the card's return edge follows `return_to`.
  return note.kind === "clarify" ? stringOf(note.payload, "return_to") : null;
}

function succeededRuntime(id: string, runtime: PhaseRuntime, run: Run | undefined): PhaseRuntime {
  if (runtime.state === "active" || runtime.state === "waiting") {
    return { ...runtime, state: "done" };
  }
  if (runtime.state !== "pending") return runtime;
  return { state: "skipped", at: 0, meta: skippedMeta(id, run) };
}

function stoppedRuntime(runtime: PhaseRuntime, failed: boolean): PhaseRuntime {
  if (runtime.state === "waiting") return { state: "cancelled", at: runtime.at, meta: "cancelled" };
  if (runtime.state !== "active") return runtime;
  return {
    state: failed ? "error" : "cancelled",
    at: runtime.at,
    meta: failed ? "failed here" : "cancelled here",
  };
}

// A queued run may be between two turns: what it reached stays, but nothing
// is executing, so a phase left open is not shown as running.
function queuedRuntime(runtime: PhaseRuntime): PhaseRuntime {
  if (runtime.state !== "active") return runtime;
  return { state: "pending", at: runtime.at, meta: "queued" };
}

function statusRuntime(id: string, runtime: PhaseRuntime, run: Run | undefined): PhaseRuntime {
  switch (run?.status) {
    case "queued":
      return queuedRuntime(runtime);
    case "succeeded":
      return succeededRuntime(id, runtime, run);
    case "failed":
    case "cancelled":
      return stoppedRuntime(runtime, run.status === "failed");
    default:
      return runtime;
  }
}

// The store's status is the source of truth for how the run as a whole ended,
// and it can land a moment before the last phase event streams in.
function applyRunStatus(
  phases: Record<string, PhaseRuntime>,
  run: Run | undefined,
  visited: boolean,
): void {
  for (const id of Object.keys(phases)) phases[id] = statusRuntime(id, phases[id], run);
  // Claimed but nothing streamed yet — show where every run begins instead
  // of a blank pipeline.
  if (run?.status === "running" && !visited && "prepare" in phases) {
    phases.prepare = { state: "active", at: 0, meta: "starting" };
  }
}

/** Where the run's attention is right now. */
function focusOf(
  spec: PipelineSpec,
  phases: Record<string, PhaseRuntime>,
  run: Run | undefined,
): string | null {
  const nodes = [...spec.nodes].reverse();
  const lastIn = (state: PhaseState) => nodes.find((node) => phases[node.id].state === state)?.id;
  const failed = run?.status === "failed" ? lastIn("error") : undefined;
  return lastIn("waiting") ?? lastIn("active") ?? failed ?? null;
}

export function derivePipeline(
  spec: PipelineSpec,
  events: RunEvent[],
  run: Run | undefined,
): PipelineRuntime {
  const phases: Record<string, PhaseRuntime> = {};
  for (const node of spec.nodes) phases[node.id] = { state: "pending", at: 0, meta: "" };
  const fold = foldEvents(events, phases);
  for (const node of spec.nodes) phases[node.id] = nodeRuntime(fold, node.id) ?? phases[node.id];
  const edges = traversedEdges(spec, fold.visits);
  const clarifyReturnTo = parkOnInterrupt(phases, fold.interrupts);
  applyRunStatus(phases, run, fold.visits.length > 0);
  const focus = focusOf(spec, phases, run);
  return { phases, edges, focus, latest: fold.latest, clarifyReturnTo };
}

/** The events the pipeline state depends on, oldest first. */
export function pipelineEvents(events: RunEvent[]): RunEvent[] {
  return events.filter(isPipelineEvent).sort((a, b) => a.id - b.id);
}
