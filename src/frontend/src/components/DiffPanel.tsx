import { useMemo } from "react";
import { FileCode2, GitBranch, GitCommitHorizontal, Plus, Minus } from "lucide-react";
import type { DiffResponse, Run } from "../lib/types";
import { diffTotals, parseDiff, type DiffRow } from "../lib/diff";
import { shortSha } from "../lib/format";
import { cn } from "../lib/cn";
import { Badge } from "./ui/badge";

function Row({ row }: { row: DiffRow }) {
  if (row.type === "hunk") {
    return (
      <div className="flex gap-3 border-y border-midnight-700/40 bg-midnight-800/50 px-3 py-1 font-mono text-[10.5px] text-glow-soft/80">
        <span className="w-[72px] shrink-0" />
        <span className="whitespace-pre">{row.text}</span>
      </div>
    );
  }
  if (row.type === "meta" || row.type === "file") {
    return (
      <div className="flex gap-3 px-3 py-0.5 font-mono text-[10.5px] text-ink-faint/70">
        <span className="w-[72px] shrink-0" />
        <span className="whitespace-pre">{row.text}</span>
      </div>
    );
  }
  const tone =
    row.type === "add"
      ? "bg-emerald-500/[0.08] text-emerald-200"
      : row.type === "del"
        ? "bg-rose-500/[0.08] text-rose-200"
        : "text-ink-muted";
  return (
    <div className={cn("flex gap-3 px-3 py-px font-mono text-[11px] leading-relaxed", tone)}>
      <span className="w-[28px] shrink-0 text-right text-ink-faint/40">{row.oldNo ?? ""}</span>
      <span className="w-[28px] shrink-0 text-right text-ink-faint/40">{row.newNo ?? ""}</span>
      <span className="whitespace-pre">
        {row.type === "add" ? "+ " : row.type === "del" ? "- " : "  "}
        {row.text || " "}
      </span>
    </div>
  );
}

export function DiffPanel({
  diff,
  run,
  loading,
}: {
  diff?: DiffResponse;
  run: Run | undefined;
  loading: boolean;
}) {
  const files = useMemo(() => (diff ? parseDiff(diff.diff) : []), [diff]);
  const totals = useMemo(() => diffTotals(files), [files]);

  return (
    <section className="surface flex h-full min-h-0 flex-col overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <GitCommitHorizontal className="h-3.5 w-3.5 text-emerald-300/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Change
        </span>
        {totals.additions + totals.deletions > 0 && (
          <span className="ml-1 flex items-center gap-1 font-mono text-[10px]">
            <span className="text-emerald-300">+{totals.additions}</span>
            <span className="text-rose-300">-{totals.deletions}</span>
          </span>
        )}
        {run?.branch && (
          <Badge tone="neutral" className="ml-auto font-mono">
            <GitBranch className="h-2.5 w-2.5" />
            {run.branch}
          </Badge>
        )}
        {run?.commit_sha && (
          <Badge tone="success" className="font-mono">
            {shortSha(run.commit_sha)}
          </Badge>
        )}
      </div>

      {diff?.files && diff.files.length > 0 && (
        <div className="flex flex-wrap gap-1 border-b border-midnight-700/40 px-3 py-2">
          {diff.files.map((file) => (
            <span
              key={file}
              className="flex items-center gap-1 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-1.5 py-0.5 font-mono text-[9.5px] text-ink-muted"
            >
              <FileCode2 className="h-2.5 w-2.5 text-glow-soft/70" />
              {file}
            </span>
          ))}
        </div>
      )}

      <div className="min-h-0 flex-1 overflow-auto bg-midnight-950/50">
        {loading && !diff ? (
          <div className="p-4 text-xs text-ink-faint">Loading diff…</div>
        ) : files.length === 0 ? (
          <div className="flex h-full min-h-[140px] flex-col items-center justify-center gap-2 p-6 text-center">
            <FileCode2 className="h-5 w-5 text-ink-faint" />
            <p className="text-[11px] text-ink-faint">
              {run?.status === "succeeded"
                ? "The run produced no file changes."
                : "Changes will appear here once the agent commits."}
            </p>
          </div>
        ) : (
          files.map((file) => (
            <details key={file.path} open className="border-b border-midnight-700/40 last:border-0">
              <summary className="sticky top-0 z-10 flex cursor-pointer list-none items-center gap-2 border-b border-midnight-700/50 bg-midnight-900/95 px-3 py-2 backdrop-blur">
                <FileCode2 className="h-3.5 w-3.5 text-glow-soft/80" />
                <span className="truncate font-mono text-[11px] text-ink">{file.path}</span>
                <span className="ml-auto flex items-center gap-2 font-mono text-[10px]">
                  <span className="flex items-center gap-0.5 text-emerald-300">
                    <Plus className="h-2.5 w-2.5" />
                    {file.additions}
                  </span>
                  <span className="flex items-center gap-0.5 text-rose-300">
                    <Minus className="h-2.5 w-2.5" />
                    {file.deletions}
                  </span>
                </span>
              </summary>
              <div className="py-1">
                {file.rows.map((row, index) => (
                  <Row key={`${file.path}-${index}`} row={row} />
                ))}
              </div>
            </details>
          ))
        )}
      </div>
    </section>
  );
}
