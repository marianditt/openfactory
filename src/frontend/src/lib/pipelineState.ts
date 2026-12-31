// Where a run stands in its pipeline, read from its steps.
import { nodeOf, type PhaseNodeSpec, type PipelineSpec } from "./pipeline";
import { stepState, type StepTone } from "./steps";
import type { Run, Step } from "./types";

export type PhaseTone = StepTone | "pending";

export interface PhaseVisit {
  step: Step;
  /** The node the run went to from here. */
  next: PhaseNodeSpec | undefined;
}

export interface PhaseState {
  tone: PhaseTone;
  /** The state in words. */
  word: string;
  /** Oldest first. */
  visits: PhaseVisit[];
}

export interface PipelineState {
  phases: Record<string, PhaseState>;
  /** The node the run's attention is on, if any. */
  focus: string | null;
  /** The newest step's number — the reference point for fading. */
  latest: number;
  /** The node that a question returns to while the run waits for its answer. */
  asker: string | null;
}

/** The last visit decides; a node without one was not reached yet, or never needed. */
function toneOf(visits: PhaseVisit[], run: Run | undefined): [string, PhaseTone] {
  const last = visits[visits.length - 1];
  if (!last) return run?.status === "succeeded" ? ["not needed", "skipped"] : ["pending", "pending"];
  const [word, tone] = stepState(last.step);
  // A queued run executes nothing, also when it was interrupted in a step.
  return run?.status === "queued" && tone === "active" ? ["queued", "pending"] : [word, tone];
}

export function pipelineState(spec: PipelineSpec, steps: Step[], run: Run | undefined): PipelineState {
  const nodes = steps.map((step) => nodeOf(spec, step.phase));
  const visits: Record<string, PhaseVisit[]> = {};
  steps.forEach((step, index) => {
    const node = nodes[index];
    if (node) (visits[node.id] ??= []).push({ step, next: nodes[index + 1] });
  });
  const phases: Record<string, PhaseState> = {};
  for (const { id } of spec.nodes) {
    const own = visits[id] ?? [];
    const [word, tone] = toneOf(own, run);
    phases[id] = { tone, word, visits: own };
  }
  const newest = steps[steps.length - 1];
  const asking = newest?.status === "waiting" && nodes[nodes.length - 1]?.id === "clarify";
  const ended = run?.status === "succeeded" || run?.status === "cancelled";
  return {
    phases,
    focus: ended ? null : (nodes[nodes.length - 1]?.id ?? null),
    latest: newest?.number ?? 0,
    asker: asking ? (nodes[nodes.length - 2]?.id ?? null) : null,
  };
}
