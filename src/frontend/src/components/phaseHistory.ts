// Every phase's visits, read from the run's events.
import type { PipelineSpec } from "../lib/pipeline";
import type { RunEvent } from "../lib/types";

export interface PhaseVisit {
  /** 1-based visit number, per phase. */
  round: number;
  /** The phase.started message (for Escalate: the interrupt's question). */
  started: string;
  /** The phase.finished message, once the visit completed. */
  finished: string;
}

/**
 * Every phase's visits with their messages, folded from the same events
 * `derivePipeline` reads. Repeated phases keep a row per round; nothing
 * the stream said about a phase is lost on the way to the card.
 */
export function phaseVisits(spec: PipelineSpec, events: RunEvent[]): Record<string, PhaseVisit[]> {
  const visits: Record<string, PhaseVisit[]> = {};
  const open: Record<string, PhaseVisit[]> = {};
  for (const node of spec.nodes) {
    visits[node.id] = [];
    open[node.id] = [];
  }
  for (const event of events) {
    if (event.type === "phase.started" || event.type === "phase.finished") {
      recordVisit(visits, open, event);
    } else if (event.type === "interrupt.created") {
      recordQuestion(open, event);
    }
  }
  return visits;
}

/** Opens a visit on `phase.started`; closes the latest on `phase.finished`. */
function recordVisit(
  visits: Record<string, PhaseVisit[]>,
  open: Record<string, PhaseVisit[]>,
  event: RunEvent,
): void {
  const phase = typeof event.data.phase === "string" ? event.data.phase : "";
  if (!(phase in visits)) return;
  const message = event.message ?? "";
  const round = visits[phase].length + 1;
  if (event.type === "phase.started") {
    const visit: PhaseVisit = { round, started: message, finished: "" };
    visits[phase].push(visit);
    open[phase].push(visit);
    return;
  }
  const visit = open[phase].pop();
  if (visit) visit.finished = message;
  else visits[phase].push({ round, started: "", finished: message });
}

/**
 * The escalation's own phase events frame the pause; the decision interrupt
 * carries the question the human must answer, so the open escalation visit
 * shows that question instead of the framing line.
 */
function recordQuestion(open: Record<string, PhaseVisit[]>, event: RunEvent): void {
  const note = recordOf(event.data.interrupt);
  if (note?.kind !== "escalation" || !("escalation" in open)) return;
  const openVisit = open.escalation[open.escalation.length - 1];
  if (openVisit && event.message) openVisit.started = event.message;
}

/** A raw event payload as a record, for the defensive reads above. */
function recordOf(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
}

export function visitText(visit: PhaseVisit): string {
  return [visit.started, visit.finished].filter(Boolean).join(" → ");
}
