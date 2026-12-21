import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Circle,
  GitCommitHorizontal,
  ListChecks,
  MessageSquareDot,
  Radio,
  Terminal,
} from "lucide-react";
import type { RunEvent } from "../lib/types";
import type { ConnectionState } from "../hooks/useRunEvents";
import { clockTime } from "../lib/format";
import { cn } from "../lib/cn";

type Filter = "all" | "logs" | "phases";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "logs", label: "Logs" },
  { id: "phases", label: "Phases" },
];

function iconFor(event: RunEvent) {
  if (event.type === "error") return { Icon: AlertTriangle, tone: "text-rose-300" };
  if (event.type === "interrupt.created" || event.type === "interrupt.answered")
    return { Icon: MessageSquareDot, tone: "text-amber-300" };
  if (event.type === "artifact.updated")
    return { Icon: GitCommitHorizontal, tone: "text-emerald-300" };
  if (event.type === "issue.created" || event.type === "run.issues")
    return { Icon: ListChecks, tone: "text-emerald-300" };
  if (event.type === "phase.finished")
    return { Icon: CheckCircle2, tone: "text-emerald-400/80" };
  if (event.type === "phase.started")
    return { Icon: ArrowRight, tone: "text-glow-soft" };
  if (event.type === "run.status")
    return { Icon: Radio, tone: "text-sky-300" };
  return { Icon: Terminal, tone: "text-ink-faint" };
}

function messageTone(event: RunEvent): string {
  if (event.level === "error" || event.type === "error") return "text-rose-200";
  if (event.type === "phase.started") return "text-glow-soft";
  if (event.type === "phase.finished") return "text-emerald-200/80";
  if (event.type === "interrupt.created") return "text-amber-200";
  const stream = event.data.stream;
  if (stream === "stderr") return "text-rose-200";
  if (stream === "system" || stream === "opencode") return "text-sky-100/80";
  if (stream === "checks") return "text-violet-200/90";
  return "text-ink-muted";
}

function typeLabel(event: RunEvent): string {
  const phase = typeof event.data.phase === "string" ? event.data.phase : null;
  if (phase) return `${event.type.replace("phase.", "")} · ${phase}`;
  return event.type.replace(".", " · ");
}

export function LogStream({
  events,
  connection,
}: {
  events: RunEvent[];
  connection: ConnectionState;
}) {
  const [filter, setFilter] = useState<Filter>("all");
  const scroller = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);

  const filtered = useMemo(() => {
    if (filter === "logs") return events.filter((event) => event.type === "log" || event.type === "error");
    if (filter === "phases")
      return events.filter((event) => event.type.startsWith("phase.") || event.type === "run.status");
    return events;
  }, [events, filter]);

  useEffect(() => {
    const node = scroller.current;
    if (node && pinned.current) {
      node.scrollTop = node.scrollHeight;
    }
  }, [filtered.length]);

  return (
    <section className="surface flex min-h-0 flex-1 flex-col overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <Radio
          className={cn(
            "h-3.5 w-3.5",
            connection === "live" ? "text-emerald-400" : "text-amber-400",
          )}
        />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Live stream
        </span>
        <span className="text-[10px] text-ink-faint">
          {connection === "live" ? "streaming" : connection === "reconnecting" ? "reconnecting…" : "not connected"}
        </span>
        <div className="ml-auto flex gap-1">
          {FILTERS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setFilter(item.id)}
              className={cn(
                "rounded-md px-2 py-1 text-[10px] font-medium uppercase tracking-wider transition",
                filter === item.id
                  ? "bg-midnight-700/70 text-glow-soft shadow-glow-sm"
                  : "text-ink-faint hover:bg-midnight-800/60 hover:text-ink-muted",
              )}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>

      <div
        ref={scroller}
        onScroll={(event) => {
          const node = event.currentTarget;
          pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight < 64;
        }}
        className="min-h-0 flex-1 overflow-y-auto px-2 py-2"
      >
        {filtered.length === 0 && (
          <div className="flex h-full items-center justify-center text-xs text-ink-faint">
            Waiting for events
            <span className="ml-1 inline-block h-3 w-1.5 animate-pulse bg-glow/70" />
          </div>
        )}

        {filtered.map((event) => {
          const { Icon, tone } = iconFor(event);
          return (
            <div
              key={event.id}
              className="group flex items-start gap-2 rounded-md px-2 py-1.5 transition hover:bg-midnight-800/40"
            >
              <span className="w-[58px] shrink-0 pt-px font-mono text-[10px] text-ink-faint/80">
                {clockTime(event.created_at)}
              </span>
              <Icon className={cn("mt-0.5 h-3.5 w-3.5 shrink-0", tone)} />
              <div className="min-w-0 flex-1">
                <div className="flex items-baseline gap-2">
                  <span className="shrink-0 font-mono text-[9px] uppercase tracking-wider text-ink-faint/80">
                    {typeLabel(event)}
                  </span>
                  {event.data.stream === "agent" && (
                    <span className="rounded bg-glow/10 px-1 text-[9px] uppercase tracking-wider text-glow-soft/90">
                      agent
                    </span>
                  )}
                </div>
                <p
                  className={cn(
                    "whitespace-pre-wrap break-words font-mono text-[11.5px] leading-relaxed",
                    messageTone(event),
                  )}
                >
                  {event.message ?? " "}
                </p>
              </div>
            </div>
          );
        })}
        <div className="flex items-center gap-2 px-2 py-2 text-[10px] text-ink-faint/70">
          <Circle className="h-2 w-2 fill-current" />
          end of stream
        </div>
      </div>
    </section>
  );
}
