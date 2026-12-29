// The header and the disclosed details of one phase's card.
import { ChevronDown, ClipboardList } from "lucide-react";
import { cn } from "../lib/cn";
import { nodeById, type PhaseEdgeSpec, type PipelineSpec } from "../lib/pipeline";
import { visitText, type PhaseVisit } from "./phaseHistory";
import { ICONS } from "./phaseIcons";
import { STATE_WORDS } from "./phaseStates";
import { STATE_STYLES } from "./phaseStyles";
import type { TimelineItemProps } from "./timelineTypes";

/** One outgoing edge, as the card discloses it: `condition → target`. */
function transitionText(spec: PipelineSpec, edge: PhaseEdgeSpec): string {
  const target = nodeById(spec, edge.to)?.label ?? edge.to;
  return edge.condition ? `${edge.condition} → ${target}` : `→ ${target}`;
}

export function CardHeader({ node, runtime, open, onToggle }: TimelineItemProps) {
  const state = runtime.state;
  const Icon = ICONS[node.id] ?? ClipboardList;
  // The visible header text glues several spans together, so the control
  // carries its own readable name.
  const name = runtime.meta
    ? `${node.label} — ${STATE_WORDS[state]} · ${runtime.meta}`
    : `${node.label} — ${STATE_WORDS[state]}`;

  return (
    <button
      type="button"
      aria-label={name}
      aria-expanded={open}
      aria-controls={panelIdOf(node.id)}
      onClick={onToggle}
      className="flex w-full items-center gap-1.5 rounded-xl px-2.5 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-glow/45 focus-visible:ring-offset-2 focus-visible:ring-offset-void"
    >
      <Icon className={cn("h-4 w-4 shrink-0", STATE_STYLES[state].icon)} />
      <span className="min-w-0 truncate text-xs font-medium tracking-wide">{node.label}</span>
      <span
        className={cn(
          "shrink-0 text-xs font-semibold uppercase tracking-[0.14em]",
          STATE_STYLES[state].icon,
        )}
      >
        {STATE_WORDS[state]}
      </span>
      {runtime.meta && (
        <span
          className={cn("ml-auto min-w-0 truncate text-xs leading-none", STATE_STYLES[state].meta)}
        >
          {runtime.meta}
        </span>
      )}
      <ChevronDown
        className={cn(
          "h-3.5 w-3.5 shrink-0 text-ink-faint transition-transform duration-200",
          open && "rotate-180",
        )}
      />
    </button>
  );
}

export function panelIdOf(nodeId: string): string {
  return `phase-details-${nodeId}`;
}

function VisitList({ visits }: { visits: PhaseVisit[] }) {
  if (visits.length === 0) return null;
  return (
    <div className="space-y-1.5">
      <p className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">Visits</p>
      {visits.map((visit) => (
        <p key={visit.round} className="flex gap-1.5 text-xs leading-relaxed text-ink-muted">
          <span className="shrink-0 font-medium text-ink-faint">Round {visit.round}</span>
          <span className="min-w-0 break-words">{visitText(visit)}</span>
        </p>
      ))}
    </div>
  );
}

function NextSteps({ spec, edges, canProceed }: TimelineItemProps) {
  if (!canProceed) {
    return (
      <p className="text-xs leading-relaxed text-ink-faint">
        The run has ended — no further transitions.
      </p>
    );
  }
  if (edges.length === 0) return null;
  return (
    <div className="space-y-1.5">
      <p className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">Next</p>
      {edges.map((edge) => (
        <p key={edge.id} className="min-w-0 break-words text-xs leading-relaxed text-ink-muted">
          {transitionText(spec, edge)}
        </p>
      ))}
    </div>
  );
}

export function CardDetails(props: TimelineItemProps) {
  const { node, runtime, visits } = props;
  const word = STATE_WORDS[runtime.state];
  return (
    <div className="space-y-2.5 border-t border-midnight-700/40 px-3 py-2.5">
      <p className="text-xs leading-relaxed text-ink-muted">{node.hint}</p>
      <p className={cn("text-xs leading-relaxed", STATE_STYLES[runtime.state].meta)}>
        {runtime.meta ? `${word} — ${runtime.meta}` : word}
      </p>
      <VisitList visits={visits} />
      <NextSteps {...props} />
    </div>
  );
}
