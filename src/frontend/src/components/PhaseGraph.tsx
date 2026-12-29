// The run pipeline as a mobile-first timeline. One column, one card per
// phase, in `PipelineSpec.nodes` order — the same complete picture the
// old overlapping graph drew (every phase, every pause, every transition)
// laid out so nothing ever overlaps and nothing ever hides behind a hover.
// Each card is a disclosure carrying its hint, its current status, every
// visit with its round and messages, and — while the run can still
// proceed — its immediate outgoing transitions as `condition → target`.
//
// The focused phase (active, waiting, or failed) opens by itself and the
// page scrolls to it, on load and on every phase change, until the reader
// scrolls manually (wheel, touch, or a navigation key). From then on the
// list stays where the reader put it and a compact sticky bar offers
// `Jump to current` to hand control back to the run. A terminal run opens
// its focus too, but says the run has ended instead of implying
// transitions that will never fire.

import { nodeById } from "../lib/pipeline";
import type { Run, RunEvent } from "../lib/types";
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
  const { spec, runtime, visits, outgoing, clarifyEdges } = model;
  return (
    <ol aria-label="Run phases" className="relative">
      {spec.nodes.map((node, index) => (
        <TimelineItem
          key={node.id}
          node={node}
          spec={spec}
          runtime={runtime.phases[node.id]}
          visits={visits[node.id] ?? []}
          edges={node.id === "clarify" ? clarifyEdges : outgoing[node.id] ?? []}
          nextRuntime={
            index + 1 < spec.nodes.length ? runtime.phases[spec.nodes[index + 1].id] : undefined
          }
          open={disclosures.isOpen(node.id)}
          focused={node.id === runtime.focus}
          canProceed={canProceed}
          latest={runtime.latest}
          isLast={index === spec.nodes.length - 1}
          track={trackItem(node.id)}
          onToggle={() => disclosures.toggle(node.id)}
        />
      ))}
    </ol>
  );
}

export function PhaseGraph({ events, run }: { events: RunEvent[]; run: Run | undefined }) {
  const model = usePipelineModel(events, run);
  const { spec, runtime } = model;

  const focusId = runtime.focus;
  const focusNode = focusId ? nodeById(spec, focusId) : undefined;
  const focusRuntime = focusId ? runtime.phases[focusId] : undefined;
  // Queued, running, and paused runs can still move; terminal ones must
  // never promise a transition again.
  const canProceed = !run || ["queued", "running", "needs_input"].includes(run.status);

  const disclosures = useDisclosures(focusId);
  const { autoFollow, setAutoFollow, trackItem, focusOnScreen } = useFollowFocus(focusId, spec);
  const showBar = !autoFollow && !focusOnScreen;

  return (
    <div className="relative mx-auto w-full max-w-[560px]">
      {showBar && focusNode && focusRuntime && (
        <JumpBar node={focusNode} state={focusRuntime.state} onJump={() => setAutoFollow(true)} />
      )}

      <PhaseList
        model={model}
        disclosures={disclosures}
        canProceed={canProceed}
        trackItem={trackItem}
      />
    </div>
  );
}
