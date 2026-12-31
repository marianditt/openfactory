// The color of the line into a phase's card.
import type { PhaseState, PhaseTone } from "../lib/pipelineState";

const COLORS: Record<PhaseTone, string> = {
  pending: "#1a2e66",
  active: "#6f8cff",
  waiting: "#fbbf24",
  done: "#34d399",
  error: "#f43f5e",
  skipped: "#27408c",
  cancelled: "#64748b",
};

function withAlpha(hex: string, alpha: number): string {
  const value = hex.replace("#", "");
  const channels = [0, 2, 4].map((at) => parseInt(value.slice(at, at + 2), 16));
  return `rgba(${channels.join(", ")}, ${alpha})`;
}

/** Newest brightest and history fading; `age` counts the steps since. */
function trailAlpha(age: number): number {
  if (age <= 0) return 1;
  if (age <= 1) return 0.85;
  return age <= 3 ? 0.7 : 0.55;
}

/** The connector into the next card, colored by where that card stands. */
export function segmentColor(target: PhaseState | undefined, latest: number): string {
  if (!target || target.tone === "pending") return withAlpha(COLORS.pending, 0.9);
  if (target.tone !== "done") return COLORS[target.tone];
  const last = target.visits[target.visits.length - 1];
  return withAlpha(COLORS.done, trailAlpha(latest - last.step.number));
}
