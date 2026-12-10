import { useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCopy,
  GitBranch,
  Hash,
  Loader2,
  ScrollText,
  Server,
  Square,
} from "lucide-react";
import type { ConnectionState } from "../hooks/useRunEvents";
import { useCancel, useRun } from "../hooks/useRuns";
import type { RunEvent } from "../lib/types";
import { relativeTime, shortId, shortSha } from "../lib/format";
import { cn } from "../lib/cn";
import { PhaseGraph } from "./PhaseGraph";
import { LogStream } from "./LogStream";
import { StatusBadge } from "./StatusBadge";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";

export function RunDetail({
  runId,
  events,
  connection,
}: {
  runId: string;
  events: RunEvent[];
  connection: ConnectionState;
}) {
  const runQuery = useRun(runId);
  const cancel = useCancel(runId);
  const [copied, setCopied] = useState(false);

  const run = runQuery.data;
  const plan = run?.plan;
  const active = run ? ["queued", "running", "needs_input"].includes(run.status) : false;

  const copyId = async () => {
    try {
      await navigator.clipboard.writeText(runId);
      setCopied(true);
      setTimeout(() => setCopied(false), 1200);
    } catch {
      /* clipboard unavailable */
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="surface relative overflow-hidden px-4 py-3">
        <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-glow/50 to-transparent" />
        <div className="flex flex-wrap items-center gap-2">
          <StatusBadge status={run?.status ?? "queued"} />
          <button
            type="button"
            onClick={copyId}
            className="flex items-center gap-1 rounded-md px-1 py-0.5 font-mono text-[10px] text-ink-faint transition hover:text-ink-muted"
            title="Copy run id"
          >
            {shortId(runId)}
            <ClipboardCopy className={cn("h-2.5 w-2.5", copied && "text-emerald-400")} />
          </button>
          {run && (
            <span className="text-[10px] text-ink-faint">started {relativeTime(run.created_at)}</span>
          )}
          <div className="ml-auto flex items-center gap-2">
            {run?.repo && (
              <Badge tone="neutral" className="font-mono">
                <Server className="h-2.5 w-2.5" />
                {run.repo}
              </Badge>
            )}
            {active && (
              <Button
                variant="danger"
                size="sm"
                disabled={cancel.isPending}
                onClick={() => cancel.mutate()}
              >
                {cancel.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Square className="h-3 w-3" />
                )}
                Cancel
              </Button>
            )}
          </div>
        </div>

        <h1 className="mt-2 text-[15px] font-medium leading-snug text-ink">
          {run?.task ?? "Loading run…"}
        </h1>

        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[10px] text-ink-faint">
          {run?.issue && (
            <span className="flex items-center gap-1">
              <Hash className="h-3 w-3" />
              {run.issue}
            </span>
          )}
          {run?.branch && (
            <span className="flex items-center gap-1 font-mono">
              <GitBranch className="h-3 w-3" />
              {run.branch}
            </span>
          )}
          {run?.commit_sha && (
            <span className="font-mono text-emerald-300/80">{shortSha(run.commit_sha)}</span>
          )}
          {plan && (
            <details className="group">
              <summary className="flex cursor-pointer list-none items-center gap-1 transition hover:text-ink-muted">
                <ScrollText className="h-3 w-3" />
                plan
              </summary>
              <pre className="mt-2 max-h-48 w-full overflow-y-auto whitespace-pre-wrap rounded-lg border border-midnight-700/60 bg-midnight-950/70 p-2.5 font-mono text-[10.5px] leading-relaxed text-ink-muted">
                {plan}
              </pre>
            </details>
          )}
        </div>

        {run?.error && (
          <div className="mt-2.5 flex items-start gap-2 rounded-lg border border-rose-500/25 bg-rose-500/[0.07] px-2.5 py-2 text-[11px] text-rose-200">
            <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="whitespace-pre-wrap">{run.error}</span>
          </div>
        )}
        {!run?.error && run?.summary && (
          <div className="mt-2.5 flex items-start gap-2 rounded-lg border border-emerald-500/20 bg-emerald-500/[0.06] px-2.5 py-2 text-[11px] text-emerald-200/90">
            <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
            <span className="whitespace-pre-wrap">{run.summary}</span>
          </div>
        )}
      </div>

      <div className="surface shrink-0 px-2.5 py-2.5">
        <div className="mb-1.5 flex items-center gap-2 px-1">
          <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
            Pipeline
          </span>
          <span className="text-[10px] text-ink-faint/70">langgraph phases</span>
        </div>
        <PhaseGraph events={events} run={run} compact />
      </div>

      <LogStream events={events} connection={connection} />
    </div>
  );
}
