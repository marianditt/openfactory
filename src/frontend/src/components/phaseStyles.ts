// How each state styles a card's marker, frame, icon, and status line.
import type { PhaseTone } from "../lib/pipelineState";

export const STATE_STYLES: Record<PhaseTone, Record<"marker" | "card" | "icon" | "meta", string>> = {
  pending: {
    marker: "border-midnight-600 bg-midnight-900",
    card: "border-midnight-700/50 bg-midnight-900/30 text-ink-faint",
    icon: "text-ink-faint",
    meta: "text-ink-faint",
  },
  active: {
    marker: "animate-pulse border-glow/60 bg-glow shadow-[0_0_10px_2px_rgba(111,140,255,0.55)]",
    card: "animate-pulse-glow border-glow/40 bg-gradient-to-b from-midnight-700/80 to-midnight-900 text-ink",
    icon: "text-glow-soft",
    meta: "text-glow-soft/90",
  },
  waiting: {
    marker:
      "animate-pulse border-amber-300/60 bg-amber-400 shadow-[0_0_10px_2px_rgba(251,191,36,0.4)]",
    card: "border-amber-400/40 bg-amber-400/[0.06] text-amber-100",
    icon: "text-amber-300",
    meta: "text-amber-200/90",
  },
  done: {
    marker: "border-emerald-400/40 bg-emerald-400",
    card: "border-emerald-500/20 bg-midnight-900/50 text-ink-muted",
    icon: "text-emerald-400/80",
    meta: "text-ink-faint",
  },
  error: {
    marker: "border-rose-400/60 bg-rose-500 shadow-[0_0_10px_2px_rgba(244,63,94,0.45)]",
    card: "border-rose-500/40 bg-rose-950/25 text-rose-200",
    icon: "text-rose-300",
    meta: "text-rose-200/80",
  },
  skipped: {
    marker: "border-dashed border-midnight-600 bg-transparent",
    card: "border-midnight-700/40 bg-transparent text-ink-faint",
    icon: "text-ink-faint",
    meta: "text-ink-faint",
  },
  cancelled: {
    marker: "border-slate-500/60 bg-slate-500",
    card: "border-midnight-700/50 bg-midnight-900/40 text-ink-faint",
    icon: "text-ink-faint",
    meta: "text-ink-faint",
  },
};
