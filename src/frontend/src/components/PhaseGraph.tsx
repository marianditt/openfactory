// The run pipeline as a mobile-first timeline. One column, one card per
// phase, in `PipelineSpec.nodes` order — the same complete picture the
// old overlapping graph drew (every phase, every pause, every transition)
// laid out so nothing ever overlaps and nothing ever hides behind a hover.
// Each card is a disclosure carrying its hint, its current status, every
// visit with the way it left, and — while the run can still
// proceed — its immediate outgoing transitions as `condition → target`.
//
// The focused phase (active, waiting, or failed) opens by itself and the
// page scrolls to it, on load and on every phase change, until the reader
// scrolls manually (wheel, touch, or a navigation key). From then on the
// list stays where the reader put it and a compact sticky bar offers
// `Jump to current` to hand control back to the run. A terminal run opens
// its focus too, but says the run has ended instead of implying
// transitions that will never fire.

import { nodeOf } from "../lib/pipeline";
import { canProceed } from "../lib/steps";
import type { Run, Step } from "../lib/types";
import { JumpBar } from "./JumpBar";
import { TimelineItem } from "./TimelineItem";
import { useDisclosures } from "./useDisclosures";
import { useFollowFocus } from "./useFollowFocus";
import { usePipelineModel } from "./usePipelineModel";

interface PhaseListProps {
  model: ReturnType<typeof usePipelineModel>;
  disclosures: ReturnType<typeof useDisclosures>;
  canProceed: boolean;
  trackItem: (id: string) => (element: HTMLLIElement | null) => void;
}

function PhaseList({ model, disclosures, canProceed, trackItem }: PhaseListProps) {
  const { spec, state, edges } = model;
  return (
    <ol aria-label="Run phases" className="relative">
      {spec.nodes.map((node, index) => (
        <TimelineItem
          key={node.id}
          node={node}
          spec={spec}
          state={state.phases[node.id]}
          edges={edges[node.id]}
          following={index + 1 < spec.nodes.length ? state.phases[spec.nodes[index + 1].id] : undefined}
          open={disclosures.isOpen(node.id)}
          focused={node.id === state.focus}
          canProceed={canProceed}
          latest={state.latest}
          isLast={index === spec.nodes.length - 1}
          track={trackItem(node.id)}
          onToggle={() => disclosures.toggle(node.id)}
        />
      ))}
    </ol>
  );
}

export function PhaseGraph({ steps, run }: { steps: Step[]; run: Run | undefined }) {
  const model = usePipelineModel(steps, run);
  const { spec, state } = model;

  const focusId = state.focus;
  const focusNode = focusId ? nodeOf(spec, focusId) : undefined;
  const disclosures = useDisclosures(focusId);
  const { autoFollow, setAutoFollow, trackItem, focusOnScreen } = useFollowFocus(focusId, spec);
  const showBar = !autoFollow && !focusOnScreen;

  return (
    <div className="relative mx-auto w-full max-w-[560px]">
      {showBar && focusNode && (
        <JumpBar node={focusNode} state={state.phases[focusNode.id]} onJump={() => setAutoFollow(true)} />
      )}

      <PhaseList
        model={model}
        disclosures={disclosures}
        canProceed={canProceed(run)}
        trackItem={trackItem}
      />
    </div>
  );
}
