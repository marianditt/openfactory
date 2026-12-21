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

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Bot,
  ChevronDown,
  ClipboardCheck,
  ClipboardList,
  Code2,
  Eye,
  FilePlus2,
  Flag,
  FlaskConical,
  GitBranch,
  GitCommitHorizontal,
  GitMerge,
  GitPullRequestArrow,
  ListTodo,
  LocateFixed,
  MessageSquareDot,
  ShieldAlert,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";
import { cn } from "../lib/cn";
import {
  derivePipeline,
  isEscalationPayload,
  nodeById,
  pipelineEvents,
  pipelineFor,
  trailAlpha,
  type PhaseEdgeSpec,
  type PhaseNodeSpec,
  type PhaseRuntime,
  type PhaseState,
  type PipelineSpec,
} from "../lib/pipeline";
import type { Run, RunEvent } from "../lib/types";

const ICONS: Record<string, LucideIcon> = {
  prepare: ClipboardList,
  interview: ListTodo,
  clarify: MessageSquareDot,
  code: Code2,
  commit: GitCommitHorizontal,
  rebase: GitBranch,
  checks: ShieldCheck,
  escalation: ShieldAlert,
  tests: FlaskConical,
  // The agent reviewer: a bot judges the diff before anything publishes.
  agent_review: Bot,
  publish: GitPullRequestArrow,
  // The human's review of the pull request, after the agent's own.
  pr_review: Eye,
  merge: GitMerge,
  file: FilePlus2,
  confirm: ClipboardCheck,
  done: Flag,
};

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
const STATE_WORDS: Record<PhaseState, string> = {
  pending: "pending",
  active: "running",
  waiting: "waiting",
  done: "done",
  error: "failed",
  skipped: "skipped",
  cancelled: "cancelled",
};

// Keys that scroll the page by hand. Pressed inside a control they belong
// to that control instead (Space on a button clicks it), so those never
// count as browsing.
const NAVIGATION_KEYS = new Set([
  "ArrowUp",
  "ArrowDown",
  "PageUp",
  "PageDown",
  "Home",
  "End",
  " ",
]);

function withAlpha(hex: string, alpha: number): string {
  const value = hex.replace("#", "");
  const r = parseInt(value.slice(0, 2), 16);
  const g = parseInt(value.slice(2, 4), 16);
  const b = parseInt(value.slice(4, 6), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

function markerClass(state: PhaseState): string {
  switch (state) {
    case "active":
      return "animate-pulse border-glow/60 bg-glow shadow-[0_0_10px_2px_rgba(111,140,255,0.55)]";
    case "waiting":
      return "animate-pulse border-amber-300/60 bg-amber-400 shadow-[0_0_10px_2px_rgba(251,191,36,0.4)]";
    case "done":
      return "border-emerald-400/40 bg-emerald-400";
    case "error":
      return "border-rose-400/60 bg-rose-500 shadow-[0_0_10px_2px_rgba(244,63,94,0.45)]";
    case "skipped":
      return "border-dashed border-midnight-600 bg-transparent";
    case "cancelled":
      return "border-slate-500/60 bg-slate-500";
    default:
      return "border-midnight-600 bg-midnight-900";
  }
}

function cardClass(state: PhaseState): string {
  switch (state) {
    case "active":
      return "animate-pulse-glow border-glow/40 bg-gradient-to-b from-midnight-700/80 to-midnight-900 text-ink";
    case "waiting":
      return "border-amber-400/40 bg-amber-400/[0.06] text-amber-100";
    case "done":
      return "border-emerald-500/20 bg-midnight-900/50 text-ink-muted";
    case "error":
      return "border-rose-500/40 bg-rose-950/25 text-rose-200";
    case "skipped":
      return "border-midnight-700/40 bg-transparent text-ink-faint/80";
    case "cancelled":
      return "border-midnight-700/50 bg-midnight-900/40 text-ink-faint";
    default:
      return "border-midnight-700/50 bg-midnight-900/30 text-ink-faint";
  }
}

function iconClass(state: PhaseState): string {
  switch (state) {
    case "active":
      return "text-glow-soft";
    case "waiting":
      return "text-amber-300";
    case "done":
      return "text-emerald-400/80";
    case "error":
      return "text-rose-300";
    default:
      return "text-ink-faint/80";
  }
}

function metaClass(state: PhaseState): string {
  switch (state) {
    case "active":
      return "text-glow-soft/90";
    case "waiting":
      return "text-amber-200/90";
    case "done":
      return "text-ink-faint";
    case "error":
      return "text-rose-200/80";
    default:
      return "text-ink-faint/80";
  }
}

/** The connector into the next card, colored by where that card stands. */
function segmentColor(target: PhaseRuntime | undefined, latest: number): string {
  if (!target) return withAlpha(STATE_COLORS.pending, 0.9);
  switch (target.state) {
    case "active":
      return STATE_COLORS.active;
    case "waiting":
      return STATE_COLORS.waiting;
    case "error":
      return STATE_COLORS.error;
    case "done":
      return withAlpha(STATE_COLORS.done, trailAlpha(target.at, latest));
    case "skipped":
      return STATE_COLORS.skipped;
    case "cancelled":
      return STATE_COLORS.cancelled;
    default:
      return withAlpha(STATE_COLORS.pending, 0.9);
  }
}

/** One outgoing edge, as the card discloses it: `condition → target`. */
function transitionText(spec: PipelineSpec, edge: PhaseEdgeSpec): string {
  const target = nodeById(spec, edge.to)?.label ?? edge.to;
  return edge.condition ? `${edge.condition} → ${target}` : `→ ${target}`;
}

// --- visit history -----------------------------------------------------------

interface PhaseVisit {
  /** 1-based visit number, per phase. */
  round: number;
  /** The phase.started message (for Escalate: the interrupt's question). */
  started: string;
  /** The phase.finished message, once the visit completed. */
  finished: string;
}

function recordOf(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : null;
}

/**
 * Every phase's visits with their messages, folded from the same events
 * `derivePipeline` reads. Repeated phases keep a row per round; nothing
 * the stream said about a phase is lost on the way to the card.
 */
function phaseVisits(spec: PipelineSpec, events: RunEvent[]): Record<string, PhaseVisit[]> {
  const visits: Record<string, PhaseVisit[]> = {};
  const open: Record<string, PhaseVisit[]> = {};
  for (const node of spec.nodes) {
    visits[node.id] = [];
    open[node.id] = [];
  }
  const escalationByInterrupt = new Map<string, PhaseVisit>();

  for (const event of events) {
    if (event.type === "phase.started" || event.type === "phase.finished") {
      const phase = typeof event.data.phase === "string" ? event.data.phase : "";
      if (!(phase in visits)) continue;
      if (event.type === "phase.started") {
        const visit: PhaseVisit = {
          round: visits[phase].length + 1,
          started: event.message ?? "",
          finished: "",
        };
        visits[phase].push(visit);
        open[phase].push(visit);
      } else {
        const visit = open[phase].pop();
        if (visit) visit.finished = event.message ?? "";
        else {
          visits[phase].push({
            round: visits[phase].length + 1,
            started: "",
            finished: event.message ?? "",
          });
        }
      }
      continue;
    }

    if (event.type === "interrupt.created") {
      // The escalation pause keeps no phase events of its own: the failing
      // loop's trailing "Waiting for a decision" pair is recorded under
      // that loop's phase id (a gate, or the agent review the reviewer
      // rejected from), and the decision interrupt is what actually marks
      // the pause. Give Escalate its own visit, from that interrupt.
      const note = recordOf(event.data.interrupt);
      if (!note) continue;
      const kind = typeof note.kind === "string" ? note.kind : "";
      const payload = recordOf(note.payload);
      if (kind !== "graph_decision" || !isEscalationPayload(payload)) continue;
      if (!("escalation" in visits)) continue;
      const id = typeof note.id === "string" ? note.id : String(note.id ?? event.id);
      const visit: PhaseVisit = {
        round: visits.escalation.length + 1,
        started: event.message ?? "",
        finished: "",
      };
      visits.escalation.push(visit);
      open.escalation.push(visit);
      escalationByInterrupt.set(id, visit);
      continue;
    }

    if (event.type === "interrupt.answered") {
      const id = typeof event.data.interrupt_id === "string" ? event.data.interrupt_id : "";
      const visit = escalationByInterrupt.get(id);
      if (visit) visit.finished = event.message ?? "";
    }
  }
  return visits;
}

function visitText(visit: PhaseVisit): string {
  return [visit.started, visit.finished].filter(Boolean).join(" → ");
}

// --- one phase ----------------------------------------------------------------

function TimelineItem({
  node,
  spec,
  runtime,
  visits,
  edges,
  nextRuntime,
  open,
  focused,
  canProceed,
  latest,
  isLast,
  track,
  onToggle,
}: {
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
}) {
  const state = runtime.state;
  const Icon = ICONS[node.id] ?? ClipboardList;
  const panelId = `phase-details-${node.id}`;
  // The visible header text glues several spans together, so the control
  // carries its own readable name.
  const name = runtime.meta
    ? `${node.label} — ${STATE_WORDS[state]} · ${runtime.meta}`
    : `${node.label} — ${STATE_WORDS[state]}`;
  const status = runtime.meta ? `${STATE_WORDS[state]} — ${runtime.meta}` : STATE_WORDS[state];

  return (
    <li
      ref={track}
      aria-current={focused ? "step" : undefined}
      className="relative pb-2.5 last:pb-0"
    >
      {!isLast && (
        <span
          aria-hidden
          className="absolute bottom-[-22px] left-[13px] top-[23px] w-[2px] rounded-full transition-colors duration-300"
          style={{ backgroundColor: segmentColor(nextRuntime, latest) }}
        />
      )}
      <div className="flex items-start gap-2">
        <span aria-hidden className="relative h-7 w-7 shrink-0">
          <span
            className={cn(
              "absolute left-1/2 top-[12px] h-2.5 w-2.5 -translate-x-1/2 rounded-full border transition-all duration-300",
              markerClass(state),
            )}
          />
        </span>
        <div
          className={cn(
            "min-w-0 flex-1 rounded-xl border transition-all duration-300",
            cardClass(state),
          )}
        >
          <button
            type="button"
            aria-label={name}
            aria-expanded={open}
            aria-controls={panelId}
            onClick={onToggle}
            className="flex w-full items-center gap-1.5 rounded-xl px-2.5 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-glow/45 focus-visible:ring-offset-2 focus-visible:ring-offset-void"
          >
            <Icon className={cn("h-4 w-4 shrink-0", iconClass(state))} />
            <span className="min-w-0 truncate text-[12px] font-medium tracking-wide">
              {node.label}
            </span>
            <span
              className={cn(
                "shrink-0 text-[9px] font-semibold uppercase tracking-[0.14em]",
                iconClass(state),
              )}
            >
              {STATE_WORDS[state]}
            </span>
            {runtime.meta && (
              <span
                className={cn(
                  "ml-auto min-w-0 truncate text-[10px] leading-none",
                  metaClass(state),
                )}
              >
                {runtime.meta}
              </span>
            )}
            <ChevronDown
              className={cn(
                "h-3.5 w-3.5 shrink-0 text-ink-faint/70 transition-transform duration-200",
                open && "rotate-180",
              )}
            />
          </button>
          {/* The region the control discloses. It keeps its id even when
              folded, so `aria-controls` always resolves; the details
              themselves exist only while open. */}
          <div id={panelId}>
            {open && (
              <div className="space-y-2.5 border-t border-midnight-700/40 px-3 py-2.5">
                <p className="text-[11px] leading-relaxed text-ink-muted">{node.hint}</p>
                <p className={cn("text-[10.5px] leading-relaxed", metaClass(state))}>{status}</p>
                {visits.length > 0 && (
                  <div className="space-y-1.5">
                    <p className="text-[9px] font-semibold uppercase tracking-[0.18em] text-ink-faint/70">
                      Visits
                    </p>
                    {visits.map((visit) => {
                      const text = visitText(visit);
                      return (
                        <p
                          key={visit.round}
                          className="flex gap-1.5 text-[10.5px] leading-relaxed text-ink-muted"
                        >
                          <span className="shrink-0 font-medium text-ink-faint">
                            Round {visit.round}
                          </span>
                          <span className="min-w-0 break-words">{text}</span>
                        </p>
                      );
                    })}
                  </div>
                )}
                {canProceed ? (
                  edges.length > 0 && (
                    <div className="space-y-1.5">
                      <p className="text-[9px] font-semibold uppercase tracking-[0.18em] text-ink-faint/70">
                        Next
                      </p>
                      {edges.map((edge) => (
                        <p
                          key={edge.id}
                          className="min-w-0 break-words text-[10.5px] leading-relaxed text-ink-muted"
                        >
                          {transitionText(spec, edge)}
                        </p>
                      ))}
                    </div>
                  )
                ) : (
                  <p className="text-[10.5px] leading-relaxed text-ink-faint">
                    The run has ended — no further transitions.
                  </p>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
    </li>
  );
}

// --- the timeline -------------------------------------------------------------

export function PhaseGraph({ events, run }: { events: RunEvent[]; run: Run | undefined }) {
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

  const focusId = runtime.focus;
  const focusNode = focusId ? nodeById(spec, focusId) : undefined;
  const focusRuntime = focusId ? runtime.phases[focusId] : undefined;
  // Queued, running, and paused runs can still move; terminal ones must
  // never promise a transition again.
  const canProceed = !run || ["queued", "running", "needs_input"].includes(run.status);

  // --- disclosures: the focused phase opens itself ----------------------------

  const [overrides, setOverrides] = useState<Record<string, boolean>>({});
  const lastFocus = useRef<string | null>(null);
  useEffect(() => {
    if (lastFocus.current === focusId) return;
    lastFocus.current = focusId;
    // A new focus re-opens the phase the run stands on and folds the cards
    // the reader flipped through back to their resting state.
    setOverrides((previous) => (Object.keys(previous).length > 0 ? {} : previous));
  }, [focusId]);

  const isOpen = useCallback(
    (id: string) => overrides[id] ?? id === focusId,
    [overrides, focusId],
  );
  const toggle = useCallback(
    (id: string) => {
      setOverrides((previous) => ({ ...previous, [id]: !(previous[id] ?? id === focusId) }));
    },
    [focusId],
  );

  // --- follow the run, until the reader takes over ----------------------------

  const [autoFollow, setAutoFollow] = useState(true);

  useEffect(() => {
    // Any deliberate scroll — wheel, touch, or a navigation key outside a
    // control — means the reader is browsing; the run stops moving the page
    // for them until they ask to follow again.
    const stop = () => setAutoFollow(false);
    const onKey = (event: KeyboardEvent) => {
      if (!NAVIGATION_KEYS.has(event.key)) return;
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        target.closest("button, a, input, select, textarea, [contenteditable]")
      ) {
        return;
      }
      stop();
    };
    window.addEventListener("wheel", stop, { passive: true });
    window.addEventListener("touchmove", stop, { passive: true });
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("wheel", stop);
      window.removeEventListener("touchmove", stop);
      window.removeEventListener("keydown", onKey);
    };
  }, []);

  const itemRefs = useRef(new Map<string, HTMLLIElement>());
  const trackers = useRef(new Map<string, (element: HTMLLIElement | null) => void>());
  const trackItem = useCallback((id: string) => {
    let tracker = trackers.current.get(id);
    if (!tracker) {
      tracker = (element: HTMLLIElement | null) => {
        if (element) itemRefs.current.set(id, element);
        else itemRefs.current.delete(id);
      };
      trackers.current.set(id, tracker);
    }
    return tracker;
  }, []);

  useEffect(() => {
    if (!autoFollow || !focusId) return;
    itemRefs.current.get(focusId)?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  }, [autoFollow, focusId]);

  // --- the sticky bar appears once the focused phase is off screen ------------

  const [focusOnScreen, setFocusOnScreen] = useState(false);
  useEffect(() => {
    if (!focusId || typeof IntersectionObserver === "undefined") return;
    const node = itemRefs.current.get(focusId);
    if (!node) return;
    const observer = new IntersectionObserver((entries) => {
      const latest = entries[entries.length - 1];
      if (latest) setFocusOnScreen(latest.isIntersecting);
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [focusId, spec]);

  const showBar = Boolean(focusNode && focusRuntime && !autoFollow && !focusOnScreen);

  return (
    <div className="relative mx-auto w-full max-w-[560px]">
      {showBar && focusNode && focusRuntime && (
        <div className="sticky top-[60px] z-20 mb-2.5">
          <div className="flex items-center gap-2 rounded-xl border border-glow/35 bg-midnight-950/90 px-2.5 py-1.5 shadow-glow-sm backdrop-blur-md">
            <span
              aria-hidden
              className={cn(
                "h-1.5 w-1.5 shrink-0 animate-pulse rounded-full",
                focusRuntime.state === "waiting"
                  ? "bg-amber-400"
                  : focusRuntime.state === "error"
                    ? "bg-rose-500"
                    : "bg-glow",
              )}
            />
            <span className="shrink-0 text-[9px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
              Current
            </span>
            <span className="min-w-0 truncate text-[11.5px] font-medium text-ink">
              {focusNode.label}
            </span>
            <span
              className={cn(
                "shrink-0 text-[9px] font-semibold uppercase tracking-[0.14em]",
                iconClass(focusRuntime.state),
              )}
            >
              {STATE_WORDS[focusRuntime.state]}
            </span>
            <button
              type="button"
              onClick={() => setAutoFollow(true)}
              className="ml-auto flex shrink-0 items-center gap-1 rounded-lg border border-glow/40 bg-glow/10 px-2 py-1 text-[10.5px] font-medium text-glow-soft transition hover:bg-glow/20 active:translate-y-px"
            >
              <LocateFixed className="h-3 w-3" />
              Jump to current
            </button>
          </div>
        </div>
      )}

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
            open={isOpen(node.id)}
            focused={node.id === focusId}
            canProceed={canProceed}
            latest={runtime.latest}
            isLast={index === spec.nodes.length - 1}
            track={trackItem(node.id)}
            onToggle={() => toggle(node.id)}
          />
        ))}
      </ol>
    </div>
  );
}
