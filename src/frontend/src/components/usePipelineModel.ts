import { useMemo } from "react";
import {
  derivePipeline,
  pipelineEvents,
  pipelineFor,
  type PhaseEdgeSpec,
} from "../lib/pipeline";
import type { Run, RunEvent } from "../lib/types";
import { phaseVisits } from "./phaseHistory";

/** The pipeline of a run, folded from its events. */
export function usePipelineModel(events: RunEvent[], run: Run | undefined) {
  const spec = useMemo(() => pipelineFor(run?.workflow), [run?.workflow]);
  const relevant = useMemo(() => pipelineEvents(events), [events]);
  const runtime = useMemo(() => derivePipeline(spec, relevant, run), [spec, relevant, run]);
  const visits = useMemo(() => phaseVisits(spec, relevant), [spec, relevant]);
  const outgoing = useMemo(() => {
    const map: Record<string, PhaseEdgeSpec[]> = {};
    for (const edge of spec.edges) {
      (map[edge.from] ??= []).push(edge);
    }
    return map;
  }, [spec]);
  // A parked Clarify card follows the pending interrupt's routing: the
  // answer returns to whoever asked (`return_to`), so that one return
  // edge is disclosed instead of both. Unparked — or an `agent_question`
  // without routing — the card discloses every way out, like every other
  // card.
  const clarifyEdges = useMemo(() => {
    const edges = outgoing["clarify"] ?? [];
    return runtime.clarifyReturnTo
      ? edges.filter((edge) => edge.to === runtime.clarifyReturnTo)
      : edges;
  }, [outgoing, runtime.clarifyReturnTo]);

  return { spec, runtime, visits, outgoing, clarifyEdges };
}
