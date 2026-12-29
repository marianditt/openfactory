import type { PhaseEdgeSpec, PhaseNodeSpec, PhaseRuntime, PipelineSpec } from "../lib/pipeline";
import type { PhaseVisit } from "./phaseHistory";

/** What one phase's card is rendered from. */
export interface TimelineItemProps {
  node: PhaseNodeSpec;
  spec: PipelineSpec;
  runtime: PhaseRuntime;
  visits: PhaseVisit[];
  edges: PhaseEdgeSpec[];
  nextRuntime: PhaseRuntime | undefined;
  open: boolean;
  focused: boolean;
  canProceed: boolean;
  latest: number;
  isLast: boolean;
  track: (element: HTMLLIElement | null) => void;
  onToggle: () => void;
}
