import { useMemo } from "react";
import { pipelineFor, type PhaseEdgeSpec, type PipelineSpec } from "../lib/pipeline";
import { pipelineState } from "../lib/pipelineState";
import type { Run, Step } from "../lib/types";

/**
 * The ways out of a node. While a question waits, its answer goes back to
 * whoever asked, so only that return is shown.
 */
function edgesFrom(spec: PipelineSpec, id: string, asker: string | null): PhaseEdgeSpec[] {
  const edges = spec.edges.filter((edge) => edge.from === id);
  const back = id === "clarify" ? edges.filter((edge) => edge.to === asker) : [];
  return back.length > 0 ? back : edges;
}

/** The pipeline of a run, read from its steps. */
export function usePipelineModel(steps: Step[], run: Run | undefined) {
  return useMemo(() => {
    const spec = pipelineFor(run?.workflow);
    const state = pipelineState(spec, steps, run);
    const edges = Object.fromEntries(
      spec.nodes.map(({ id }) => [id, edgesFrom(spec, id, state.asker)]),
    );
    return { spec, state, edges };
  }, [steps, run]);
}
