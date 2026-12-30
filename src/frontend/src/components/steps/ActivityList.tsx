// What happened while a step ran, oldest first, one block per attempt.
import { useState } from "react";
import {
  AlertTriangle,
  Brain,
  Gauge,
  MessageSquare,
  MessageSquareDot,
  Settings2,
  Terminal,
  Wrench,
  type LucideIcon,
} from "lucide-react";
import { cn } from "../../lib/cn";
import { clockTime } from "../../lib/format";
import { attemptText, joinResults, toolTarget, type ShownActivity } from "../../lib/steps";
import type { Activity, StepAttempt } from "../../lib/types";
import { FormattedContent } from "../FormattedContent";
import { PlainText } from "./PlainText";

const KINDS: Record<Activity["kind"], [string, LucideIcon]> = {
  thought: ["Thought", Brain],
  message: ["Said", MessageSquare],
  tool_call: ["Tool", Wrench],
  tool_result: ["Tool result", Wrench],
  usage: ["Usage", Gauge],
  action: ["OpenFactory", Settings2],
  output: ["Program output", Terminal],
  asked: ["Waiting for you", MessageSquareDot],
  answered: ["You answered", MessageSquareDot],
  error: ["Error", AlertTriangle],
};

function ToolCall({ entry }: { entry: ShownActivity }) {
  const [open, setOpen] = useState(false);
  const failed = entry.result?.failed ?? false;
  return (
    <div className="min-w-0">
      <button
        type="button"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        className="max-w-full break-all text-left text-xs text-ink-muted"
      >
        <span className="font-medium text-ink">{entry.tool}</span> {toolTarget(entry.input)}
        {failed && <span className="ml-1.5 text-rose-300">refused or failed</span>}
      </button>
      {open && (
        <div className="mt-1 space-y-1.5">
          <PlainText text={JSON.stringify(entry.input ?? {}, null, 2)} />
          {entry.result ? (
            <PlainText text={entry.result.text || "(no output)"} />
          ) : (
            <p className="text-xs text-ink-faint">No result was recorded.</p>
          )}
        </div>
      )}
    </div>
  );
}

function Said({ entry }: { entry: ShownActivity }) {
  if (entry.kind === "output" || entry.kind === "tool_result") return <PlainText text={entry.text} />;
  if (!entry.text) return null;
  return (
    <div className={cn("break-words text-xs text-ink-muted", entry.kind === "error" && "text-rose-300")}>
      <FormattedContent content={entry.text} />
    </div>
  );
}

function Entry({ entry }: { entry: ShownActivity }) {
  const [label, Icon] = KINDS[entry.kind];
  return (
    <li className="flex min-w-0 gap-2">
      <Icon aria-hidden className="mt-0.5 h-3.5 w-3.5 shrink-0 text-ink-faint" />
      <div className="min-w-0 flex-1">
        <p className="flex items-baseline gap-2 text-xs text-ink-faint">
          <span>{label}</span>
          <time className="font-mono">{clockTime(entry.time)}</time>
        </p>
        {entry.kind === "tool_call" ? <ToolCall entry={entry} /> : <Said entry={entry} />}
      </div>
    </li>
  );
}

function Entries({ entries }: { entries: ShownActivity[] }) {
  return (
    <ul className="space-y-2">
      {entries.map((entry, index) => (
        <Entry key={index} entry={entry} />
      ))}
    </ul>
  );
}

export function ActivityList({ entries, attempts }: { entries: Activity[]; attempts: StepAttempt[] }) {
  const shown = joinResults(entries);
  const before = shown.filter((entry) => entry.attempt === null);
  return (
    <div className="space-y-3">
      {before.length > 0 && <Entries entries={before} />}
      {attempts.map((attempt, index) => (
        <div key={index} className="space-y-2">
          <p className="break-words border-b border-midnight-700/40 pb-1 text-xs font-medium text-ink-muted">
            Attempt {index + 1} · {attemptText(attempt)}
          </p>
          <Entries entries={shown.filter((entry) => entry.attempt === index + 1)} />
        </div>
      ))}
    </div>
  );
}
