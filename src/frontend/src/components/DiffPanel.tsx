import { useMemo } from "react";
import { FileCode2, GitBranch, GitCommitHorizontal, Plus, Minus } from "lucide-react";
import type { DiffResponse, Run } from "../lib/types";
import { diffTotals, parseDiff, type DiffRow } from "../lib/diff";
import { shortSha } from "../lib/format";
import { cn } from "../lib/cn";
import { Badge } from "./ui/badge";

type FileDiff = ReturnType<typeof parseDiff>[number];

/** A row that is not a line of code: a hunk header or file metadata. */
function NoteRow({ text, className }: { text: string; className: string }) {
  return (
    <div className={className}>
      <span className="w-[72px] shrink-0" />
      <span className="whitespace-pre">{text}</span>
    </div>
  );
}

function codeStyle(type: DiffRow["type"]): { tone: string; sign: string } {
  if (type === "add") return { tone: "bg-emerald-500/[0.08] text-emerald-200", sign: "+ " };
  if (type === "del") return { tone: "bg-rose-500/[0.08] text-rose-200", sign: "- " };
  return { tone: "text-ink-muted", sign: "  " };
}

function CodeRow({ row }: { row: DiffRow }) {
  const { tone, sign } = codeStyle(row.type);
  return (
    <div className={cn("flex gap-3 px-3 py-px font-mono text-xs leading-relaxed", tone)}>
      <span className="w-[28px] shrink-0 text-right text-ink-faint">{row.oldNo ?? ""}</span>
      <span className="w-[28px] shrink-0 text-right text-ink-faint">{row.newNo ?? ""}</span>
      <span className="whitespace-pre">
        {sign}
        {row.text || " "}
      </span>
    </div>
  );
}

function Row({ row }: { row: DiffRow }) {
  if (row.type === "hunk") {
    return (
      <NoteRow
        text={row.text}
        className="flex gap-3 border-y border-midnight-700/40 bg-midnight-800/50 px-3 py-1 font-mono text-xs text-glow-soft/80"
      />
    );
  }
  if (row.type === "meta" || row.type === "file") {
    return <NoteRow text={row.text} className="flex gap-3 px-3 py-0.5 font-mono text-xs text-ink-faint" />;
  }
  return <CodeRow row={row} />;
}

function DiffHeader({ totals, run }: { totals: ReturnType<typeof diffTotals>; run: Run | undefined }) {
  return (
    <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
      <GitCommitHorizontal className="h-3.5 w-3.5 text-emerald-300/80" />
      <span className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
        Change
      </span>
      {totals.additions + totals.deletions > 0 && (
        <span className="ml-1 flex items-center gap-1 font-mono text-xs">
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
  );
}

function FileChips({ files }: { files: string[] }) {
  return (
    <div className="flex flex-wrap gap-1 border-b border-midnight-700/40 px-3 py-2">
      {files.map((file) => (
        <span
          key={file}
          className="flex items-center gap-1 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-1.5 py-0.5 font-mono text-[9.5px] text-ink-muted"
        >
          <FileCode2 className="h-2.5 w-2.5 text-glow-soft/70" />
          {file}
        </span>
      ))}
    </div>
  );
}

export function FileSection({ file }: { file: FileDiff }) {
  return (
    <details open className="border-b border-midnight-700/40 last:border-0">
      <summary className="sticky top-0 z-10 flex cursor-pointer list-none items-center gap-2 border-b border-midnight-700/50 bg-midnight-900/95 px-3 py-2 backdrop-blur">
        <FileCode2 className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="truncate font-mono text-xs text-ink">{file.path}</span>
        <span className="ml-auto flex items-center gap-2 font-mono text-xs">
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
  );
}

function NoChanges({ run }: { run: Run | undefined }) {
  return (
    <div className="flex h-full min-h-[140px] flex-col items-center justify-center gap-2 p-6 text-center">
      <FileCode2 className="h-5 w-5 text-ink-faint" />
      <p className="text-xs text-ink-faint">
        {run?.status === "succeeded"
          ? "The run produced no file changes."
          : "Changes will appear here once the agent commits."}
      </p>
    </div>
  );
}

function DiffBody({ files, run, loading }: { files: FileDiff[]; run: Run | undefined; loading: boolean }) {
  if (loading) return <div className="p-4 text-xs text-ink-faint">Loading diff…</div>;
  if (files.length === 0) return <NoChanges run={run} />;
  return files.map((file) => <FileSection key={file.path} file={file} />);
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
      <DiffHeader totals={totals} run={run} />

      {diff?.files && diff.files.length > 0 && <FileChips files={diff.files} />}

      <div className="min-h-0 flex-1 overflow-auto bg-midnight-950/50">
        <DiffBody files={files} run={run} loading={loading && !diff} />
      </div>
    </section>
  );
}
