// Each phase state's word and color.
import { trailAlpha, type PhaseRuntime, type PhaseState } from "../lib/pipeline";

const STATE_COLORS: Record<PhaseState, string> = {
  pending: "#1a2e66",
  active: "#6f8cff",
  waiting: "#fbbf24",
  done: "#34d399",
  error: "#f43f5e",
  skipped: "#27408c",
  cancelled: "#64748b",
};

// The state as one plain word — visible on every card, so the timeline
// never relies on color alone and never buries state in a tooltip.
export const STATE_WORDS: Record<PhaseState, string> = {
  pending: "pending",
  active: "running",
  waiting: "waiting",
  done: "done",
  error: "failed",
  skipped: "skipped",
  cancelled: "cancelled",
};

function withAlpha(hex: string, alpha: number): string {
  const value = hex.replace("#", "");
  const channels = [0, 2, 4].map((at) => parseInt(value.slice(at, at + 2), 16));
  return `rgba(${channels.join(", ")}, ${alpha})`;
}

/** The connector into the next card, colored by where that card stands. */
export function segmentColor(target: PhaseRuntime | undefined, latest: number): string {
  if (!target || target.state === "pending") return withAlpha(STATE_COLORS.pending, 0.9);
  if (target.state === "done") {
    return withAlpha(STATE_COLORS.done, trailAlpha(target.at, latest));
  }
  return STATE_COLORS[target.state];
}
