// A run as the list of its steps. One step is open at a time. The newest one
// opens by itself until the reader scrolls or opens a step; "Jump to current"
// follows the run again.
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronDown, ClipboardList, LocateFixed, Radio, UserRound, type LucideIcon } from "lucide-react";
import { isOpenStep, useSteps } from "../../hooks/useSteps";
import { cn } from "../../lib/cn";
import { clockTime } from "../../lib/format";
import { phaseLabel, runEvents, stepDuration, stepState, type StepTone } from "../../lib/steps";
import type { Run, RunEvent, Step } from "../../lib/types";
import { ICONS } from "../phaseIcons";
import { STATE_STYLES } from "../phaseStyles";
import { useStopOnBrowsing } from "../useFollowFocus";
import { ErrorText } from "../ui/section";
import { StepDetails } from "./StepDetails";

// The entry for what belongs to no step.
const RUN = "run";

type Selected = number | typeof RUN | null;

/** The time now, refreshed every second while something is going on. */
function useNow(ticking: boolean): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!ticking) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [ticking]);
  return now;
}

interface CardProps {
  id: Exclude<Selected, null>;
  icon: LucideIcon;
  title: string;
  tone: StepTone;
  state: string;
  aside: string;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}

function Card({ id, icon: Icon, title, tone, state, aside, open, onToggle, children }: CardProps) {
  const style = STATE_STYLES[tone];
  const panel = `step-${id}`;
  return (
    <li data-step={id} className={cn("min-w-0 rounded-xl border", style.card)}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={panel}
        onClick={onToggle}
        className="flex w-full items-center gap-2 rounded-xl px-2.5 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-glow/45"
      >
        {id !== RUN && (
          <span className="w-5 shrink-0 text-right font-mono text-xs text-ink-faint">{id}</span>
        )}
        <Icon className={cn("h-4 w-4 shrink-0", style.icon)} />
        <span className="min-w-0 flex-1">
          <span className="block truncate text-[13px] font-medium">{title}</span>
          <span className={cn("block truncate text-xs", style.meta)}>{state}</span>
        </span>
        <span className="shrink-0 font-mono text-xs text-ink-faint">{aside}</span>
        <ChevronDown
          className={cn("h-3.5 w-3.5 shrink-0 text-ink-faint transition-transform", open && "rotate-180")}
        />
      </button>
      <div id={panel}>{open && children}</div>
    </li>
  );
}

function RunEntry({ events, open, onToggle }: { events: RunEvent[]; open: boolean; onToggle: () => void }) {
  return (
    <Card
      id={RUN}
      icon={Radio}
      title="Run"
      tone="skipped"
      state="what belongs to no step"
      aside={String(events.length)}
      open={open}
      onToggle={onToggle}
    >
      <ul className="space-y-1 border-t border-midnight-700/40 px-3 py-2.5">
        {events.map((event) => (
          <li key={event.id} className="flex gap-2 text-xs text-ink-muted">
            <time className="shrink-0 font-mono text-ink-faint">{clockTime(event.created_at)}</time>
            <span className={cn("min-w-0 whitespace-pre-wrap break-words", event.level === "error" && "text-rose-300")}>
              {event.message}
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function StepCard({
  step,
  run,
  open,
  onToggle,
  children,
}: {
  step: Step;
  run: Run | undefined;
  open: boolean;
  onToggle: () => void;
  children: ReactNode;
}) {
  const now = useNow(isOpenStep(step));
  const [state, tone] = stepState(step);
  const tries = step.attempts.length;
  return (
    <Card
      id={step.number}
      icon={step.phase === "human" ? UserRound : (ICONS[step.phase] ?? ClipboardList)}
      title={phaseLabel(step.phase, run?.workflow)}
      tone={tone}
      state={tries > 1 ? `${state} · ${tries} attempts` : state}
      aside={step.number === 0 ? "" : stepDuration(step, now)}
      open={open}
      onToggle={onToggle}
    >
      {children}
    </Card>
  );
}

/** Which entry is open, and whether that follows the run. */
function useSelection(newest: number | undefined) {
  // Undefined follows the run; null has nothing open.
  const [chosen, setChosen] = useState<Selected | undefined>(undefined);
  const following = chosen === undefined;
  const open = following ? (newest ?? null) : chosen;
  const stop = useCallback(() => {
    setChosen((previous) => (previous === undefined ? (newest ?? undefined) : previous));
  }, [newest]);
  useStopOnBrowsing(stop);
  return {
    open,
    following,
    choose: setChosen,
    toggle: (id: Selected) => setChosen(id === open ? null : id),
    follow: () => setChosen(undefined),
  };
}

function EmptyTimeline({ run }: { run: Run | undefined }) {
  const active = !run || ["queued", "running", "needs_input"].includes(run.status);
  return (
    <p className="p-6 text-center text-xs text-ink-faint">
      {active ? "The first step has not started yet." : "Not recorded"}
    </p>
  );
}

export function StepTimeline({
  runId,
  run,
  events,
  signal,
}: {
  runId: string;
  run: Run | undefined;
  events: RunEvent[];
  /** Changes whenever a step may have new activity. */
  signal: number;
}) {
  const { data: steps = [], isLoading, error } = useSteps(runId);
  const newest = steps[steps.length - 1]?.number;
  const { open, following, choose, toggle, follow } = useSelection(newest);
  const outside = runEvents(events);
  const box = useRef<HTMLDivElement>(null);

  // The newest step is the last one, so its end is the end of the list.
  const showEnd = useCallback(() => {
    if (following && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [following]);
  useEffect(showEnd, [showEnd, newest]);

  const openStep = (number: number) => {
    choose(number);
    box.current?.querySelector(`[data-step="${number}"]`)?.scrollIntoView?.({ block: "nearest" });
  };

  return (
    <section aria-label="Steps" className="surface relative flex h-full min-h-0 flex-col overflow-hidden">
      <div ref={box} className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden p-2">
        <ErrorText error={error} />
        <ol className="space-y-2">
          {outside.length > 0 && (
            <RunEntry events={outside} open={open === RUN} onToggle={() => toggle(RUN)} />
          )}
          {steps.map((step) => (
            <StepCard
              key={step.number}
              step={step}
              run={run}
              open={open === step.number}
              onToggle={() => toggle(step.number)}
            >
              <StepDetails
                context={{ runId, run, steps, onOpen: openStep }}
                step={step}
                signal={signal}
                onGrow={showEnd}
              />
            </StepCard>
          ))}
        </ol>
        {steps.length === 0 && !isLoading && !error && <EmptyTimeline run={run} />}
      </div>
      {!following && newest !== undefined && (
        <button
          type="button"
          onClick={follow}
          className="absolute bottom-3 left-1/2 flex -translate-x-1/2 items-center gap-1.5 rounded-full border border-glow/40 bg-midnight-950/95 px-3 py-1.5 text-xs font-medium text-glow-soft shadow-glow-sm"
        >
          <LocateFixed className="h-3 w-3" />
          Jump to current
        </button>
      )}
    </section>
  );
}
