import { useMemo } from "react";
import {
  Background,
  BackgroundVariant,
  Handle,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import {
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
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";
import { phasesFor, type Run, type RunEvent } from "../lib/types";
import { cn } from "../lib/cn";

export type PhaseState = "pending" | "active" | "done" | "error";

export function derivePhases(
  events: RunEvent[],
  run: Run | undefined,
): Record<string, PhaseState> {
  const phases = phasesFor(run?.workflow);
  const states: Record<string, PhaseState> = {};
  for (const phase of phases) states[phase.id] = "pending";

  for (const event of events) {
    const phase = event.data.phase;
    if (typeof phase !== "string" || !(phase in states)) continue;
    if (event.type === "phase.started") states[phase] = "active";
    if (event.type === "phase.finished") states[phase] = "done";
  }

  if (!run) return states;

  if (run.status === "succeeded") {
    for (const phase of phases) states[phase.id] = "done";
  } else if (run.status === "queued") {
    for (const phase of phases) states[phase.id] = "pending";
  } else if (run.status === "failed") {
    const active = phases.find((phase) => states[phase.id] === "active");
    if (active) states[active.id] = "error";
    else {
      const pending = phases.find((phase) => states[phase.id] === "pending");
      if (pending) states[pending.id] = "error";
    }
  } else if (run.status === "needs_input") {
    if (run.workflow === "plan") {
      // Paused on the confirm decision, an interview question, or feedback.
      if (states.confirm !== "done" && states.file !== "done") {
        const waiting = states.confirm === "active" ? "confirm" : "clarify";
        states[waiting] = "active";
      }
    } else if (run.pr_number && states.review !== "done") states.review = "active";
    // An escalation emits under the failing gate's phase, already active;
    // don't mislabel that pause as a clarification question.
    else if (
      states.checks !== "active" &&
      states.tests !== "active" &&
      states.clarify !== "done"
    ) {
      states.clarify = "active";
    }
  }

  return states;
}

const ICONS: Record<string, LucideIcon> = {
  prepare: ClipboardList,
  clarify: MessageSquareDot,
  code: Code2,
  commit: GitCommitHorizontal,
  rebase: GitBranch,
  checks: ShieldCheck,
  tests: FlaskConical,
  publish: GitPullRequestArrow,
  review: Eye,
  merge: GitMerge,
  interview: ListTodo,
  confirm: MessageSquareDot,
  file: FilePlus2,
  done: Flag,
};

type PhaseNodeData = { label: string; state: PhaseState; icon: string };

function PhaseNode({ data }: NodeProps<Node<PhaseNodeData>>) {
  const Icon = ICONS[data.icon] ?? ClipboardList;
  const state = data.state;
  return (
    <div
      className={cn(
        "relative w-[122px] rounded-xl border px-3 py-2.5 text-left transition-all duration-300",
        state === "pending" &&
          "border-midnight-700/70 bg-midnight-900/80 text-ink-faint",
        state === "active" &&
          "animate-pulse-glow border-glow/50 bg-gradient-to-b from-midnight-700 to-midnight-900 text-ink",
        state === "done" &&
          "border-emerald-500/30 bg-midnight-900/80 text-ink-muted",
        state === "error" &&
          "border-rose-500/50 bg-rose-950/30 text-rose-200 shadow-[0_0_24px_-6px_rgba(244,63,94,0.5)]",
      )}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-1 !w-1 !border-0 !bg-transparent"
      />
      <div className="flex items-center gap-2">
        <Icon
          className={cn(
            "h-3.5 w-3.5",
            state === "active" && "text-glow-soft",
            state === "done" && "text-emerald-400/90",
            state === "error" && "text-rose-300",
          )}
        />
        <span className="text-[11px] font-medium tracking-wide">{data.label}</span>
        {state === "active" && (
          <span className="ml-auto h-1.5 w-1.5 animate-pulse rounded-full bg-glow shadow-[0_0_8px_2px_rgba(111,140,255,0.7)]" />
        )}
        {state === "done" && (
          <span className="ml-auto h-1.5 w-1.5 rounded-full bg-emerald-400/80" />
        )}
      </div>
      <Handle
        type="source"
        position={Position.Right}
        className="!h-1 !w-1 !border-0 !bg-transparent"
      />
    </div>
  );
}

const nodeTypes = { phase: PhaseNode };

export function PhaseGraph({
  events,
  run,
  compact = false,
}: {
  events: RunEvent[];
  run: Run | undefined;
  compact?: boolean;
}) {
  const phases = derivePhases(events, run);
  const layout = phasesFor(run?.workflow);

  const nodes = useMemo<Node<PhaseNodeData>[]>(
    () =>
      layout.map((phase, index) => ({
        id: phase.id,
        type: "phase",
        position: { x: index * 158, y: 0 },
        data: { label: phase.label, state: phases[phase.id], icon: phase.id },
        draggable: false,
        selectable: false,
      })),
    [phases, layout],
  );

  const edges = useMemo<Edge[]>(
    () =>
      layout.slice(0, -1).map((phase, index) => {
        const next = layout[index + 1];
        const state = phases[phase.id];
        const color =
          state === "done"
            ? "rgba(52,211,153,0.45)"
            : state === "active"
              ? "rgba(111,140,255,0.8)"
              : state === "error"
                ? "rgba(244,63,94,0.35)"
                : "rgba(26,46,102,0.9)";
        return {
          id: `${phase.id}-${next.id}`,
          source: phase.id,
          target: next.id,
          animated: state === "active",
          style: { stroke: color, strokeWidth: state === "active" ? 2 : 1.5 },
        };
      }),
    [phases, layout],
  );

  return (
    <div
      className={cn(
        "relative w-full overflow-hidden rounded-xl border border-midnight-700/60 bg-midnight-950/60",
        compact ? "h-[158px]" : "h-[176px]",
      )}
    >
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(500px_120px_at_50%_0%,rgba(59,91,219,0.16),transparent)]" />
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.22 }}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable={false}
        zoomOnScroll={false}
        zoomOnDoubleClick={false}
        panOnDrag={false}
        preventScrolling={false}
        proOptions={{ hideAttribution: true }}
        className="[&_.react-flow\_\_pane]:cursor-default"
      >
        <Background
          variant={BackgroundVariant.Dots}
          gap={22}
          size={1}
          color="rgba(111,140,255,0.12)"
        />
      </ReactFlow>
    </div>
  );
}
