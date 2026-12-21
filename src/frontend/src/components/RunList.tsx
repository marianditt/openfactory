import { useMemo, useState } from "react";
import { Inbox, ListFilter } from "lucide-react";
import type { Run } from "../lib/types";
import { relativeTime, shortId, truncate } from "../lib/format";
import { cn } from "../lib/cn";
import { StatusDot } from "./StatusBadge";

type Filter = "all" | "active" | "attention";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "active", label: "Active" },
  { id: "attention", label: "Attention" },
];

export function RunList({
  runs,
  selectedId,
  onSelect,
}: {
  runs: Run[];
  selectedId: string | null;
  onSelect: (id: string) => void;
}) {
  const [filter, setFilter] = useState<Filter>("all");

  const filtered = useMemo(() => {
    if (filter === "active") {
      return runs.filter((run) => ["queued", "running"].includes(run.status));
    }
    if (filter === "attention") {
      return runs.filter((run) => run.status === "needs_input" || run.status === "failed");
    }
    return runs;
  }, [runs, filter]);

  return (
    <section className="surface flex min-h-0 flex-1 flex-col">
      <div className="flex items-center justify-between px-4 pt-3.5">
        <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          <ListFilter className="h-3.5 w-3.5" />
          Runs
          <span className="rounded-full border border-midnight-600/60 bg-midnight-800/60 px-1.5 py-px text-[10px] text-ink-muted">
            {runs.length}
          </span>
        </div>
      </div>

      <div className="flex gap-1 px-3 pt-2.5">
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

      <div className="mt-2 flex-1 space-y-1.5 overflow-y-auto p-2.5">
        {filtered.length === 0 && (
          <div className="flex flex-col items-center gap-2 px-4 py-10 text-center">
            <Inbox className="h-6 w-6 text-ink-faint" />
            <p className="text-xs text-ink-faint">
              {runs.length === 0 ? "Dispatch your first run to begin." : "Nothing in this filter."}
            </p>
          </div>
        )}

        {filtered.map((run) => {
          const selected = run.id === selectedId;
          return (
            <button
              key={run.id}
              type="button"
              onClick={() => onSelect(run.id)}
              className={cn(
                "group relative w-full rounded-xl border px-3 py-2.5 text-left transition-all duration-150",
                selected
                  ? "border-glow/40 bg-midnight-800/90 shadow-glow"
                  : "border-midnight-700/50 bg-midnight-900/40 hover:border-midnight-600/80 hover:bg-midnight-850/70",
              )}
            >
              {selected && (
                <span className="absolute left-0 top-3 h-8 w-px rounded-full bg-glow shadow-[0_0_10px_2px_rgba(111,140,255,0.6)]" />
              )}
              <div className="flex items-start gap-2">
                <span className="mt-1.5">
                  <StatusDot status={run.status} />
                </span>
                <div className="min-w-0 flex-1">
                  <p
                    className={cn(
                      "text-[12.5px] leading-snug",
                      selected ? "text-ink" : "text-ink-muted group-hover:text-ink",
                    )}
                  >
                    {truncate(run.task, 96)}
                  </p>
                  <div className="mt-1.5 flex items-center gap-2 text-[10px] text-ink-faint">
                    <span className="font-mono">{shortId(run.id)}</span>
                    <span className="h-2.5 w-px bg-midnight-600/70" />
                    <span>{relativeTime(run.updated_at)}</span>
                    {run.status === "needs_input" && (
                      <span className="rounded-full border border-amber-400/40 bg-amber-400/15 px-1.5 py-px text-[9px] font-semibold uppercase tracking-wider text-amber-300">
                        needs you
                      </span>
                    )}
                    {run.cancel_requested && (
                      <span className="rounded-full border border-rose-400/40 bg-rose-400/15 px-1.5 py-px text-[9px] font-semibold uppercase tracking-wider text-rose-300">
                        cancelling
                      </span>
                    )}
                    {run.workflow === "plan" && (
                      <span className="rounded-full border border-violet-400/40 bg-violet-400/15 px-1.5 py-px text-[9px] font-semibold uppercase tracking-wider text-violet-300">
                        plan
                      </span>
                    )}
                    {run.pr_number && (
                      <span
                        className={cn(
                          "rounded-full border px-1.5 py-px text-[9px] font-semibold uppercase tracking-wider",
                          run.pr_state === "merged"
                            ? "border-emerald-400/40 bg-emerald-400/15 text-emerald-300"
                            : "border-sky-400/40 bg-sky-400/15 text-sky-300",
                        )}
                      >
                        {run.pr_state === "merged" ? "merged" : `pr #${run.pr_number}`}
                      </span>
                    )}
                    <span className="ml-auto truncate font-mono text-[9px] uppercase tracking-wider">
                      {run.repo || "no repo"}
                    </span>
                  </div>
                </div>
              </div>
            </button>
          );
        })}
      </div>
    </section>
  );
}
