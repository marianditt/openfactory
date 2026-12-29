import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  ChevronUp,
  Circle,
  GitCommitHorizontal,
  ListChecks,
  Loader2,
  MessageSquareDot,
  Radio,
  Terminal,
} from "lucide-react";
import type { RunEvent } from "../lib/types";
import type { ConnectionState } from "../hooks/useRunEvents";
import { clockTime } from "../lib/format";
import { cn } from "../lib/cn";
import { buildLogEntries, runningEntryIds, type LogDetail, type LogEntry } from "../lib/logEntries";
import { FormattedContent } from "./FormattedContent";

type Filter = "all" | "logs" | "phases";
type JumpTarget = "phase" | "decision" | "error";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "logs", label: "Logs" },
  { id: "phases", label: "Phases" },
];

const JUMP_TARGETS: { id: JumpTarget; label: string; matches: (entry: LogEntry) => boolean }[] = [
  { id: "phase", label: "Phase", matches: (entry) => entry.kind === "phase" },
  { id: "decision", label: "Decision", matches: (entry) => entry.type.startsWith("interrupt.") },
  { id: "error", label: "Error", matches: (entry) => entry.error },
];

const BUTTON =
  "flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium uppercase tracking-wider transition";
const IDLE = "text-ink-faint hover:bg-midnight-800/60 hover:text-ink-muted";
const ACTIVE = "bg-midnight-700/70 text-glow-soft shadow-glow-sm";

function EntryIcon({ entry, running }: { entry: LogEntry; running: boolean }) {
  const shape = "mt-0.5 h-3.5 w-3.5 shrink-0";
  if (running)
    return <Loader2 role="status" aria-label="Running" className={cn(shape, "animate-spin text-glow-soft")} />;
  if (entry.error) return <AlertTriangle className={cn(shape, "text-rose-300")} />;
  if (entry.state === "passed") return <CheckCircle2 className={cn(shape, "text-emerald-400/80")} />;
  const Icon = entry.type.startsWith("interrupt.")
    ? MessageSquareDot
    : entry.type === "artifact.updated"
      ? GitCommitHorizontal
      : entry.type === "issue.created" || entry.type === "run.issues"
        ? ListChecks
        : entry.kind === "phase"
          ? ArrowRight
          : Terminal;
  return <Icon className={cn(shape, "text-ink-faint")} />;
}

function Detail({ detail, preformatted }: { detail: LogDetail; preformatted: boolean }) {
  return (
    <div>
      {detail.label && <div className="text-ink-faint">{detail.label}</div>}
      {preformatted ? (
        <pre className="whitespace-pre-wrap break-words font-mono">{detail.content}</pre>
      ) : (
        <FormattedContent content={detail.content} />
      )}
    </div>
  );
}

/** Scroll position of the stream: pinned to the end, or on a jumped-to entry. */
function useStreamScroll(filtered: LogEntry[], eventCount: number, filter: Filter) {
  const [current, setCurrent] = useState<number | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);

  useEffect(() => {
    const node = scroller.current;
    if (node && pinned.current) {
      node.scrollTop = node.scrollHeight;
    }
  }, [eventCount, filter]);

  const jump = (target: JumpTarget, direction: 1 | -1) => {
    const { matches } = JUMP_TARGETS.find((item) => item.id === target)!;
    const candidates = filtered.filter(matches);
    const next =
      direction === 1
        ? candidates.find((entry) => current === null || entry.id > current)
        : [...candidates].reverse().find((entry) => current === null || entry.id < current);
    if (!next) return;
    pinned.current = false;
    setCurrent(next.id);
    scroller.current?.querySelector(`[data-entry-id="${next.id}"]`)?.scrollIntoView?.({ block: "start" });
  };

  const jumpToLatest = () => {
    pinned.current = true;
    setCurrent(filtered[filtered.length - 1]?.id ?? null);
    const node = scroller.current;
    if (node) node.scrollTop = node.scrollHeight;
  };

  const onScroll = (node: HTMLDivElement) => {
    pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight < 64;
  };

  return { current, scroller, jump, jumpToLatest, onScroll };
}

/** Which entries show their details. */
function useOpenEntries() {
  const [showDetails, setShowDetails] = useState(false);
  // Entries the user opened or closed against the `showDetails` default.
  const [toggled, setToggled] = useState<ReadonlySet<number>>(new Set());

  const toggle = (id: number) =>
    setToggled((previous) => {
      const next = new Set(previous);
      if (!next.delete(id)) next.add(id);
      return next;
    });

  const toggleAll = () => {
    setShowDetails((value) => !value);
    setToggled(new Set());
  };

  const isOpen = (id: number) => showDetails !== toggled.has(id);

  return { showDetails, isOpen, toggle, toggleAll };
}

function connectionLabel(connection: ConnectionState): string {
  if (connection === "live") return "streaming";
  return connection === "reconnecting" ? "reconnecting…" : "not connected";
}

function StreamHeader({
  connection,
  filter,
  onFilter,
  children,
}: {
  connection: ConnectionState;
  filter: Filter;
  onFilter: (filter: Filter) => void;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
      <Radio
        className={cn(
          "h-3.5 w-3.5",
          connection === "live" ? "text-emerald-400" : "text-amber-400",
        )}
      />
      <span className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
        Live stream
      </span>
      <span className="text-xs text-ink-faint">{connectionLabel(connection)}</span>
      <div className="ml-auto flex gap-1">
        {FILTERS.map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => onFilter(item.id)}
            className={cn(BUTTON, filter === item.id ? ACTIVE : IDLE)}
          >
            {item.label}
          </button>
        ))}
      </div>
      <div className="flex w-full flex-wrap items-center gap-1">{children}</div>
    </div>
  );
}

function JumpControls({
  onJump,
  onLatest,
}: {
  onJump: (target: JumpTarget, direction: 1 | -1) => void;
  onLatest: () => void;
}) {
  const [target, setTarget] = useState<JumpTarget>("phase");
  return (
    <>
      <select
        aria-label="Jump target"
        value={target}
        onChange={(event) => setTarget(event.target.value as JumpTarget)}
        className="ml-auto rounded-md bg-midnight-900 px-1 py-1 text-xs text-ink-muted"
      >
        {JUMP_TARGETS.map((item) => (
          <option key={item.id} value={item.id}>
            {item.label}
          </option>
        ))}
      </select>
      <button type="button" onClick={() => onJump(target, -1)} className={cn(BUTTON, IDLE)}>
        <ChevronUp className="h-3 w-3" />
        Previous
      </button>
      <button type="button" onClick={() => onJump(target, 1)} className={cn(BUTTON, IDLE)}>
        <ChevronDown className="h-3 w-3" />
        Next
      </button>
      <button type="button" onClick={onLatest} className={cn(BUTTON, IDLE)}>
        <ArrowDown className="h-3 w-3" />
        Latest
      </button>
    </>
  );
}

function DetailsButton({
  entry,
  open,
  onToggle,
}: {
  entry: LogEntry;
  open: boolean;
  onToggle: (id: number) => void;
}) {
  const steps = entry.kind === "activity" ? entry.details.length : 0;
  return (
    <button
      type="button"
      aria-expanded={open}
      onClick={() => onToggle(entry.id)}
      className="flex items-center gap-1 text-ink-faint transition hover:text-ink-muted"
    >
      {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
      {open ? "Hide details" : "Show details"}
      {steps > 1 && ` (${steps} steps)`}
    </button>
  );
}

function DetailList({ entry }: { entry: LogEntry }) {
  return (
    <div className="mt-1 space-y-2 border-l border-midnight-700/60 pl-2">
      {entry.details.map((detail) => (
        <Detail
          key={detail.id}
          // A single step or output block is already named by the headline.
          detail={
            detail.label === entry.title || detail.label === "output"
              ? { ...detail, label: null }
              : detail
          }
          preformatted={detail.label === "output" || detail.label === "command"}
        />
      ))}
    </div>
  );
}

function EntryBody({
  entry,
  open,
  onToggle,
}: {
  entry: LogEntry;
  open: boolean;
  onToggle: (id: number) => void;
}) {
  const detailed = entry.details.length > 0;
  return (
    <div
      className={cn(
        "min-w-0 flex-1 break-words text-xs leading-relaxed",
        entry.error ? "text-rose-200" : "text-ink-muted",
      )}
    >
      <FormattedContent content={entry.title} />
      {detailed && <DetailsButton entry={entry} open={open} onToggle={onToggle} />}
      {open && detailed && <DetailList entry={entry} />}
    </div>
  );
}

function EntryRow({
  entry,
  current,
  running,
  children,
}: {
  entry: LogEntry;
  current: boolean;
  running: boolean;
  children: ReactNode;
}) {
  return (
    <div
      data-entry-id={entry.id}
      data-entry-kind={entry.kind}
      aria-current={current ? "true" : undefined}
      className={cn(
        "flex items-start gap-2 rounded-md px-2 py-1.5 transition hover:bg-midnight-800/40",
        current && "bg-midnight-800/60",
      )}
    >
      <span className="w-[66px] shrink-0 pt-px font-mono text-xs text-ink-faint">
        {clockTime(entry.at)}
      </span>
      <EntryIcon entry={entry} running={running} />
      {children}
    </div>
  );
}

function filterEntries(entries: LogEntry[], filter: Filter): LogEntry[] {
  if (filter === "logs") return entries.filter((entry) => entry.category === "log");
  if (filter === "phases") return entries.filter((entry) => entry.category === "phase");
  return entries;
}

export function LogStream({
  events,
  connection,
}: {
  events: RunEvent[];
  connection: ConnectionState;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const { showDetails, isOpen, toggle, toggleAll } = useOpenEntries();
  const entries = useMemo(() => buildLogEntries(events), [events]);
  const filtered = useMemo(() => filterEntries(entries, filter), [entries, filter]);
  const running = runningEntryIds(entries, filtered);
  const { current, scroller, jump, jumpToLatest, onScroll } = useStreamScroll(
    filtered,
    events.length,
    filter,
  );

  return (
    <section className="surface flex min-h-0 flex-1 flex-col overflow-hidden">
      <StreamHeader connection={connection} filter={filter} onFilter={setFilter}>
        <button
          type="button"
          aria-pressed={showDetails}
          onClick={toggleAll}
          className={cn(BUTTON, showDetails ? ACTIVE : IDLE)}
        >
          Details
        </button>
        <JumpControls onJump={jump} onLatest={jumpToLatest} />
      </StreamHeader>

      <div
        ref={scroller}
        onScroll={(event) => onScroll(event.currentTarget)}
        className="min-h-0 flex-1 overflow-y-auto px-2 py-2"
      >
        {filtered.length === 0 && (
          <div className="flex h-full items-center justify-center text-xs text-ink-faint">
            Waiting for events
            <span className="ml-1 inline-block h-3 w-1.5 animate-pulse bg-glow/70" />
          </div>
        )}

        {filtered.map((entry) => (
          <EntryRow
            key={entry.id}
            entry={entry}
            current={current === entry.id}
            running={running.has(entry.id)}
          >
            <EntryBody entry={entry} open={isOpen(entry.id)} onToggle={toggle} />
          </EntryRow>
        ))}
        <div className="flex items-center gap-2 px-2 py-2 text-xs text-ink-faint">
          <Circle className="h-2 w-2 fill-current" />
          end of stream
        </div>
      </div>
    </section>
  );
}
