// The run pipeline. A vertical rail of the workflow's phases with every
// possible transition drawn: the happy path down the spine, conditional
// pauses (Clarify, Escalate) as side cards in the gutter, and loops, skips,
// and decisions as labeled curves sweeping the corridor on the right.
//
// The design is deliberately DOM-first: the rail, markers, and cards are
// plain flex rows, so the graph renders at any width — including phones —
// without scaling anything down. Only the curves are drawn, from measured
// node positions, and they fade in behind the cards. The trail (where the
// run came from) glows brightest right behind the current phase and fades
// with age; transition conditions appear as tiny labels exactly when they
// become reachable, and every node carries its full transition list as a
// tooltip.

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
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
  MessageSquareDot,
  ShieldAlert,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";
import { cn } from "../lib/cn";
import {
  derivePipeline,
  nodeById,
  pipelineEvents,
  pipelineFor,
  sideNodeIds,
  trailAlpha,
  type PhaseNodeSpec,
  type PhaseRuntime,
  type PhaseState,
  type PipelineSpec,
} from "../lib/pipeline";
import type { Run, RunEvent } from "../lib/types";

// Layout constants. Row heights are fixed (h-9), so the spine geometry is
// stable and only the curves need measuring.
const ROW_H = 36;
const RAIL_X = 13; // left edge of the 2px spine segments (center 14)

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
  publish: GitPullRequestArrow,
  review: Eye,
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

// Where each curve attaches to its nodes, staggered so parallel edges never
// overlap: [source dy, target dy] relative to the row's center.
const OFFSETS: Record<string, [number, number]> = {
  "code-clarify": [-12, -6],
  "clarify-code": [4, 12],
  "checks-code": [-4, -5],
  "tests-code": [-6, 1],
  "checks-escalation": [6, -3],
  "tests-escalation": [2, 3],
  "escalation-code": [0, -11],
  "tests-done": [8, 2],
  "review-done": [0, -6],
  "interview-clarify": [-12, -6],
  "clarify-interview": [4, 12],
  "confirm-clarify": [-6, 3],
};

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
    case "skipped":
    case "cancelled":
      return "text-ink-faint/70";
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

/** The spine segment into a node, colored by that node's state. */
function segmentStyle(target: PhaseRuntime, latest: number): { color: string; glow: boolean } {
  switch (target.state) {
    case "active":
      return { color: STATE_COLORS.active, glow: true };
    case "waiting":
      return { color: STATE_COLORS.waiting, glow: true };
    case "error":
      return { color: STATE_COLORS.error, glow: true };
    case "done":
      return { color: withAlpha(STATE_COLORS.done, trailAlpha(target.at, latest)), glow: false };
    case "skipped":
      return { color: STATE_COLORS.skipped, glow: false };
    case "cancelled":
      return { color: STATE_COLORS.cancelled, glow: false };
    default:
      return { color: withAlpha(STATE_COLORS.pending, 0.9), glow: false };
  }
}

function nodeTooltip(spec: PipelineSpec, id: string): string {
  const node = nodeById(spec, id);
  if (!node) return "";
  const outgoing = spec.edges
    .filter((edge) => edge.from === id)
    .map((edge) => {
      const label = nodeById(spec, edge.to)?.label ?? edge.to;
      return edge.condition ? `→ ${label} · ${edge.condition}` : `→ ${label}`;
    });
  const head = `${node.label} — ${node.hint}`;
  return outgoing.length > 0 ? `${head}\n${outgoing.join("\n")}` : head;
}

// --- measured geometry -------------------------------------------------------

interface NodePoint {
  cy: number;
  left: number;
  right: number;
}

interface Metrics {
  width: number;
  points: Record<string, NodePoint>;
}

function samePoints(a: Record<string, NodePoint>, b: Record<string, NodePoint>): boolean {
  const keys = Object.keys(b);
  if (Object.keys(a).length !== keys.length) return false;
  return keys.every((key) => {
    const pa = a[key];
    const pb = b[key];
    return pa && pb && pa.cy === pb.cy && pa.left === pb.left && pa.right === pb.right;
  });
}

interface CurveRender {
  id: string;
  d: string;
  arrow: string;
  color: string;
  width: number;
  dashed: boolean;
  label: { text: string; top: number; color: string } | null;
}

/** A small triangle at (x, y) pointing along the unit tangent into the tip. */
function arrowPath(x: number, y: number, tx: number, ty: number, size = 4.2): string {
  const length = Math.hypot(tx, ty) || 1;
  const ux = tx / length;
  const uy = ty / length;
  const px = -uy;
  const py = ux;
  const bx = x - ux * size;
  const by = y - uy * size;
  return `M ${x} ${y} L ${bx + px * size * 0.62} ${by + py * size * 0.62} L ${
    bx - px * size * 0.62
  } ${by - py * size * 0.62} Z`;
}

// --- rows --------------------------------------------------------------------

function RailRow({
  node,
  runtime,
  target,
  spanRows,
  latest,
  tooltip,
  track,
}: {
  node: PhaseNodeSpec;
  runtime: PhaseRuntime;
  target: PhaseRuntime | undefined;
  spanRows: number;
  latest: number;
  tooltip: string;
  track: (element: HTMLElement | null) => void;
}) {
  const state = runtime.state;
  const faded = state === "done" || state === "skipped" || state === "cancelled";
  const alpha = faded ? trailAlpha(runtime.at, latest) : 1;
  const segment = spanRows > 0 && target ? segmentStyle(target, latest) : null;
  const Icon = ICONS[node.id] ?? ClipboardList;

  return (
    <div ref={track} className="relative flex h-9 items-center">
      <span
        aria-hidden
        style={{ opacity: alpha }}
        className={cn(
          "absolute left-[9px] top-1/2 h-2.5 w-2.5 -translate-y-1/2 rounded-full border transition-all duration-300",
          markerClass(state),
        )}
      />
      {segment && (
        <span
          aria-hidden
          className="absolute w-[2px] rounded-full transition-colors duration-300"
          style={{
            left: RAIL_X,
            top: 23,
            height: spanRows * ROW_H - 10,
            backgroundColor: segment.color,
            boxShadow: segment.glow ? `0 0 8px 1px ${withAlpha(segment.color, 0.45)}` : undefined,
          }}
        />
      )}
      <div
        className={cn(
          "relative ml-7 flex h-8 min-w-0 flex-1 items-center gap-1.5 rounded-lg border px-2.5 transition-all duration-300",
          cardClass(state),
        )}
        title={tooltip}
      >
        <Icon className={cn("h-3.5 w-3.5 shrink-0", iconClass(state))} />
        <span className="shrink-0 text-[11px] font-medium tracking-wide">{node.label}</span>
        {runtime.meta && (
          <span className={cn("ml-auto truncate text-[9.5px] leading-none", metaClass(state))}>
            {runtime.meta}
          </span>
        )}
      </div>
    </div>
  );
}

function SideCard({
  node,
  runtime,
  tooltip,
  track,
}: {
  node: PhaseNodeSpec;
  runtime: PhaseRuntime;
  tooltip: string;
  track: (element: HTMLElement | null) => void;
}) {
  const state = runtime.state;
  const Icon = ICONS[node.id] ?? MessageSquareDot;
  return (
    <div
      ref={track}
      className={cn(
        "relative ml-4 flex h-9 flex-col justify-center gap-[3px] rounded-lg border px-2 transition-all duration-300",
        cardClass(state),
      )}
      title={tooltip}
    >
      <div className="flex items-center gap-1.5">
        <Icon className={cn("h-3 w-3 shrink-0", iconClass(state))} />
        <span className="truncate text-[10px] font-medium leading-none">{node.label}</span>
        {(state === "active" || state === "waiting") && (
          <span
            aria-hidden
            className={cn(
              "ml-auto h-1 w-1 animate-pulse rounded-full",
              state === "active" ? "bg-glow" : "bg-amber-400",
            )}
          />
        )}
      </div>
      <span
        className={cn(
          "truncate text-[8.5px] leading-none",
          runtime.meta ? metaClass(state) : "text-ink-faint/70",
        )}
      >
        {runtime.meta || node.hint}
      </span>
    </div>
  );
}

// --- the graph ---------------------------------------------------------------

export function PhaseGraph({ events, run }: { events: RunEvent[]; run: Run | undefined }) {
  const spec = useMemo(() => pipelineFor(run?.workflow), [run?.workflow]);
  const relevant = useMemo(() => pipelineEvents(events), [events]);
  const runtime = useMemo(() => derivePipeline(spec, relevant, run), [spec, relevant, run]);
  const sideIds = useMemo(() => sideNodeIds(spec), [spec]);

  const tooltips = useMemo(() => {
    const map: Record<string, string> = {};
    for (const node of spec.nodes) map[node.id] = nodeTooltip(spec, node.id);
    return map;
  }, [spec]);

  // Row order bookkeeping for the spine segments.
  const spanRows = useMemo(() => {
    const map: Record<string, number> = {};
    // A straight-line loop (not forEach): the analyzer must see the
    // assignments to `previous` to keep its type at the tail assignment.
    let index = 0;
    let previous: { id: string; index: number } | null = null;
    for (const row of spec.rows) {
      if (row.id) {
        if (previous) map[previous.id] = index - previous.index;
        previous = { id: row.id, index };
      }
      index += 1;
    }
    if (previous) map[previous.id] = 0;
    return map;
  }, [spec]);

  const nextRail = useMemo(() => {
    const map: Record<string, string | null> = {};
    const railRows = spec.rows.map((row) => row.id).filter((id): id is string => Boolean(id));
    railRows.forEach((id, index) => {
      map[id] = railRows[index + 1] ?? null;
    });
    return map;
  }, [spec]);

  // Gutter labels stack in source-row order, sorted by the curve's attach
  // offset so each label sits beside its own curve.
  const labelSlots = useMemo(() => {
    const slots: Record<string, number> = {};
    const seen: Record<string, { order: number[] }> = {};
    for (const edge of spec.edges) {
      if (edge.kind !== "curve" || !edge.labeled) continue;
      const dy = OFFSETS[edge.id]?.[0] ?? 0;
      const entry = (seen[edge.from] ??= { order: [] });
      entry.order.push(dy);
      entry.order.sort((a, b) => a - b);
      slots[edge.id] = entry.order.indexOf(dy);
    }
    return slots;
  }, [spec]);

  // --- measurement (curves only; everything else is plain flow layout) ------

  const rootRef = useRef<HTMLDivElement | null>(null);
  const nodeRefs = useRef(new Map<string, HTMLElement>());
  const trackers = useRef(new Map<string, (element: HTMLElement | null) => void>());
  const [metrics, setMetrics] = useState<Metrics | null>(null);

  const trackNode = useCallback((id: string) => {
    let tracker = trackers.current.get(id);
    if (!tracker) {
      tracker = (element: HTMLElement | null) => {
        if (element) nodeRefs.current.set(id, element);
        else nodeRefs.current.delete(id);
      };
      trackers.current.set(id, tracker);
    }
    return tracker;
  }, []);

  const measure = useCallback(() => {
    const root = rootRef.current;
    if (!root) return;
    const rootRect = root.getBoundingClientRect();
    const points: Record<string, NodePoint> = {};
    for (const [id, element] of nodeRefs.current) {
      const rect = element.getBoundingClientRect();
      points[id] = {
        cy: rect.top - rootRect.top + rect.height / 2,
        left: rect.left - rootRect.left,
        right: rect.right - rootRect.left,
      };
    }
    setMetrics((previous) => {
      if (previous && previous.width === rootRect.width && samePoints(previous.points, points)) {
        return previous;
      }
      return { width: rootRect.width, points };
    });
  }, []);

  useLayoutEffect(() => {
    measure();
  }, [measure, spec]);

  useEffect(() => {
    const root = rootRef.current;
    if (!root || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => measure());
    observer.observe(root);
    return () => observer.disconnect();
  }, [measure]);

  // --- curve geometry --------------------------------------------------------

  const curves = useMemo<CurveRender[]>(() => {
    if (!metrics) return [];
    const corridor = metrics.width - 14;
    const result: CurveRender[] = [];
    for (const edge of spec.edges) {
      if (edge.kind !== "curve") continue;
      const from = metrics.points[edge.from];
      const to = metrics.points[edge.to];
      if (!from || !to) continue;
      const [dyFrom, dyTo] = OFFSETS[edge.id] ?? [0, 0];
      const fromSide = sideIds.has(edge.from);
      const toSide = sideIds.has(edge.to);
      const sameRow = Math.abs(from.cy - to.cy) < 6;

      let d: string;
      let tip: [number, number];
      let tangent: [number, number];

      if (!fromSide && !toSide) {
        // rail → rail: leave right, sweep the corridor, re-enter from the right.
        const x1 = from.right + 2;
        const y1 = from.cy + dyFrom;
        const x2 = to.right + 2;
        const y2 = to.cy + dyTo;
        d = `M ${x1} ${y1} C ${corridor} ${y1}, ${corridor} ${y2}, ${x2} ${y2}`;
        tip = [x2, y2];
        tangent = [x2 - corridor, 0];
      } else if (!fromSide && toSide) {
        // rail → side card, a short hook into the gutter.
        const x1 = from.right + 2;
        const y1 = from.cy + dyFrom;
        const x2 = to.left - 3;
        const y2 = to.cy + dyTo;
        if (sameRow) {
          const mx = (x1 + x2) / 2;
          d = `M ${x1} ${y1 - 4} C ${mx} ${y1 - 15}, ${mx} ${y2 - 11}, ${x2} ${y2 - 3}`;
          tip = [x2, y2 - 3];
          tangent = [x2 - mx, 8];
        } else {
          d = `M ${x1} ${y1} C ${x1 + 20} ${y1}, ${x2 - 18} ${y2}, ${x2} ${y2}`;
          tip = [x2, y2];
          tangent = [18, 0];
        }
      } else if (fromSide && !toSide) {
        // side card → rail: back onto the spine.
        if (sameRow) {
          const x1 = from.left - 3;
          const y1 = from.cy + dyFrom;
          const x2 = to.right + 2;
          const y2 = to.cy + dyTo;
          const mx = (x1 + x2) / 2;
          d = `M ${x1} ${y1 + 3} C ${mx} ${y1 + 14}, ${mx} ${y2 + 11}, ${x2} ${y2 + 3}`;
          tip = [x2, y2 + 3];
          tangent = [x2 - mx, -8];
        } else {
          const x1 = from.right + 2;
          const y1 = from.cy + dyFrom;
          const x2 = to.right + 2;
          const y2 = to.cy + dyTo;
          d = `M ${x1} ${y1} C ${corridor} ${y1}, ${corridor} ${y2}, ${x2} ${y2}`;
          tip = [x2, y2];
          tangent = [x2 - corridor, 0];
        }
      } else {
        continue; // side → side transitions do not exist in the specs
      }

      // Styling: taken transitions glow with the destination and fade with
      // age; untouched ones stay faint and dashed but always visible; ones
      // that could fire next brighten a step.
      const traversedAt = runtime.edges[edge.id] ?? 0;
      const targetState = runtime.phases[edge.to]?.state ?? "pending";
      const sourceState = runtime.phases[edge.from]?.state ?? "pending";
      const imminent =
        sourceState === "active" || sourceState === "waiting" || sourceState === "error";

      let color: string;
      let width: number;
      let dashed: boolean;
      let alpha = 1;
      if (traversedAt) {
        const stateColor = STATE_COLORS[targetState === "pending" ? "done" : targetState];
        alpha = trailAlpha(traversedAt, runtime.latest);
        color = withAlpha(stateColor, alpha);
        width = 1.6;
        dashed = false;
      } else if (imminent) {
        color = "rgba(111,140,255,0.4)";
        width = 1.25;
        dashed = true;
      } else {
        color = "rgba(26,46,102,0.7)";
        width = 1.25;
        dashed = true;
      }

      let label: CurveRender["label"] = null;
      if (edge.labeled && edge.condition && !fromSide && (traversedAt || imminent)) {
        label = {
          text: edge.condition,
          top: from.cy - 16 + (labelSlots[edge.id] ?? 0) * 11,
          color: traversedAt
            ? withAlpha(STATE_COLORS[targetState === "pending" ? "done" : targetState], Math.min(1, alpha + 0.15))
            : "rgba(141,151,179,0.95)",
        };
      }

      result.push({
        id: edge.id,
        d,
        arrow: arrowPath(tip[0], tip[1], tangent[0], tangent[1]),
        color,
        width,
        dashed,
        label,
      });
    }
    return result;
  }, [metrics, spec, runtime, sideIds, labelSlots]);

  return (
    <div ref={rootRef} className="relative isolate mx-auto w-full max-w-[600px] pb-1 pr-7">
      {/* Curves sit underneath the cards: a crossing edge slips behind a
          node, the way every graph editor draws it. */}
      {metrics && (
        <svg
          aria-hidden
          className="pointer-events-none absolute inset-0 z-[1] h-full w-full overflow-visible"
        >
          {curves.map((curve) => (
            <g key={curve.id}>
              <path
                d={curve.d}
                fill="none"
                stroke={curve.color}
                strokeWidth={curve.width}
                strokeLinecap="round"
                strokeDasharray={curve.dashed ? "3 4" : undefined}
              />
              <path d={curve.arrow} fill={curve.color} />
            </g>
          ))}
        </svg>
      )}

      {/* The spine's entry stub. */}
      <span
        aria-hidden
        className="absolute left-[13px] top-0 z-[1] h-[13px] w-[2px] rounded-full bg-midnight-700/70"
      />

      <ol className="relative z-[2] grid grid-cols-[minmax(0,1fr)_116px]">
        {spec.rows.map((row, index) => {
          const node = row.id ? nodeById(spec, row.id) : undefined;
          const side = row.side ? nodeById(spec, row.side) : undefined;
          const nextId = node ? nextRail[node.id] ?? null : null;
          return (
            <li key={row.id ?? `spacer-${index}`} className="contents">
              {node ? (
                <RailRow
                  node={node}
                  runtime={runtime.phases[node.id]}
                  target={nextId ? runtime.phases[nextId] : undefined}
                  spanRows={spanRows[node.id] ?? 0}
                  latest={runtime.latest}
                  tooltip={tooltips[node.id] ?? ""}
                  track={trackNode(node.id)}
                />
              ) : (
                <div />
              )}
              {side ? (
                <SideCard
                  node={side}
                  runtime={runtime.phases[side.id]}
                  tooltip={tooltips[side.id] ?? ""}
                  track={trackNode(side.id)}
                />
              ) : (
                <div />
              )}
            </li>
          );
        })}
      </ol>

      {/* Condition labels, above the curves they name. */}
      {metrics && (
        <div aria-hidden className="pointer-events-none absolute inset-0 z-[3]">
          {curves.map((curve) => {
            if (!curve.label) return null;
            return (
              <span
                key={curve.id}
                className="absolute truncate rounded bg-midnight-950/90 px-1 text-[8.5px] font-medium leading-[10px]"
                style={{
                  top: curve.label.top,
                  right: 10,
                  maxWidth: 108,
                  textAlign: "right",
                  color: curve.label.color,
                }}
              >
                {curve.label.text}
              </span>
            );
          })}
        </div>
      )}
    </div>
  );
}
