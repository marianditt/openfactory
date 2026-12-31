import type { PhaseEdgeSpec, PhaseNodeSpec, PipelineSpec } from "../lib/pipeline";
import type { PhaseState } from "../lib/pipelineState";

/** What one phase's card is rendered from. */
export interface TimelineItemProps {
  node: PhaseNodeSpec;
  spec: PipelineSpec;
  state: PhaseState;
  edges: PhaseEdgeSpec[];
  /** The state of the next card, which colors the line to it. */
  following: PhaseState | undefined;
  open: boolean;
  focused: boolean;
  canProceed: boolean;
  latest: number;
  isLast: boolean;
  track: (element: HTMLLIElement | null) => void;
  onToggle: () => void;
}
