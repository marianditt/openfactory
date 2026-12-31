import { LocateFixed } from "lucide-react";
import { cn } from "../lib/cn";
import type { PhaseNodeSpec } from "../lib/pipeline";
import type { PhaseState, PhaseTone } from "../lib/pipelineState";
import { STATE_STYLES } from "./phaseStyles";

function dotColor(tone: PhaseTone): string {
  if (tone === "waiting") return "bg-amber-400";
  return tone === "error" ? "bg-rose-500" : "bg-glow";
}

/** The sticky bar that hands control of the page back to the run. */
export function JumpBar({
  node,
  state,
  onJump,
}: {
  node: PhaseNodeSpec;
  state: PhaseState;
  onJump: () => void;
}) {
  return (
    <div className="sticky top-[60px] z-20 mb-2.5">
      <div className="flex items-center gap-2 rounded-xl border border-glow/35 bg-midnight-950/90 px-2.5 py-1.5 shadow-glow-sm backdrop-blur-md">
        <span
          aria-hidden
          className={cn("h-1.5 w-1.5 shrink-0 animate-pulse rounded-full", dotColor(state.tone))}
        />
        <span className="shrink-0 text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Current
        </span>
        <span className="min-w-0 truncate text-xs font-medium text-ink">{node.label}</span>
        <span
          className={cn(
            "shrink-0 text-xs font-semibold uppercase tracking-[0.14em]",
            STATE_STYLES[state.tone].icon,
          )}
        >
          {state.word}
        </span>
        <button
          type="button"
          onClick={onJump}
          className="ml-auto flex shrink-0 items-center gap-1 rounded-lg border border-glow/40 bg-glow/10 px-2 py-1 text-xs font-medium text-glow-soft transition hover:bg-glow/20 active:translate-y-px"
        >
          <LocateFixed className="h-3 w-3" />
          Jump to current
        </button>
      </div>
    </div>
  );
}
