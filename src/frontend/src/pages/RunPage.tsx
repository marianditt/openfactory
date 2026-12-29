import { useState, type ReactNode } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ClipboardCopy,
  Download,
  GitBranch,
  GitCompareArrows,
  Hash,
  ListTree,
  Loader2,
  MessageSquareDot,
  RotateCcw,
  ScrollText,
  Server,
  ShieldCheck,
  Square,
} from "lucide-react";
import {
  useCancel,
  useCanResumeVerification,
  useDiff,
  useResumeVerification,
  useRetry,
  useRun,
  useRunInterrupts,
} from "../hooks/useRuns";
import { useRunEvents } from "../hooks/useRunEvents";
import { qualityReportUrl } from "../lib/api";
import { relativeTime, shortId, shortSha } from "../lib/format";
import { cn } from "../lib/cn";
import type { Run, RunEvent } from "../lib/types";
import { PhaseGraph } from "../components/PhaseGraph";
import { LogStream } from "../components/LogStream";
import { DiffPanel } from "../components/DiffPanel";
import { InterruptPanel } from "../components/InterruptPanel";
import { IssuesCard } from "../components/IssuesCard";
import { PullRequestCard } from "../components/PullRequestCard";
import { StatusBadge } from "../components/StatusBadge";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";

type Tab = "stream" | "changes";
type Connection = ReturnType<typeof useRunEvents>["connection"];

function CopyIdButton({ runId }: { runId: string }) {
  const [copied, setCopied] = useState(false);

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
    <button
      type="button"
      onClick={() => { void copyId(); }}
      className="flex items-center gap-1 rounded-md px-1 py-0.5 font-mono text-xs text-ink-faint transition hover:text-ink-muted"
      title="Copy run id"
    >
      {shortId(runId)}
      <ClipboardCopy className={cn("h-2.5 w-2.5", copied && "text-emerald-400")} />
    </button>
  );
}

function CancelButton({ runId, requested }: { runId: string; requested: boolean | undefined }) {
  const cancel = useCancel(runId);
  const cancelling = cancel.isPending || Boolean(requested);
  return (
    <Button
      variant="danger"
      size="sm"
      disabled={cancelling}
      onClick={() => cancel.mutate()}
      title={
        requested
          ? "The worker is stopping this run; it will be cancelled shortly."
          : "Stop this run, even mid-phase"
      }
    >
      {cancelling ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
      ) : (
        <Square className="h-3 w-3" />
      )}
      {cancelling ? "Cancelling…" : "Cancel"}
    </Button>
  );
}

function ResumeButton({ runId, status }: { runId: string; status: Run["status"] | undefined }) {
  const resumeVerification = useResumeVerification(runId);
  const canResume = useCanResumeVerification(runId, status === "cancelled");
  if (!canResume.data?.eligible) return null;
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={resumeVerification.isPending}
      onClick={() => resumeVerification.mutate()}
      title="Re-run this run's checks and tests: it rebases onto the latest base (picking up fixes) and never returns to the agent. A failing gate escalates immediately."
    >
      {resumeVerification.isPending ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
      ) : (
        <ShieldCheck className="h-3 w-3" />
      )}
      {resumeVerification.isPending ? "Resuming…" : "Resume checks"}
    </Button>
  );
}

function RetryButton({ runId }: { runId: string }) {
  const retry = useRetry(runId);
  const navigate = useNavigate();

  const retryRun = () => {
    retry.mutate(undefined, {
      onSuccess: (newRun) => navigate(`/runs/${newRun.id}`),
    });
  };

  return (
    <Button
      variant="outline"
      size="sm"
      disabled={retry.isPending}
      onClick={retryRun}
      title="Start a fresh run with the same task and repository. Already-pushed commits or PRs are not undone."
    >
      {retry.isPending ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
      ) : (
        <RotateCcw className="h-3 w-3" />
      )}
      {retry.isPending ? "Retrying…" : "Retry"}
    </Button>
  );
}

function RunActions({ runId, run }: { runId: string; run: Run | undefined }) {
  const active = run ? ["queued", "running", "needs_input"].includes(run.status) : false;
  const retriable = run ? ["failed", "cancelled"].includes(run.status) : false;
  return (
    <div className="ml-auto flex items-center gap-2">
      {run?.repo && (
        <Badge tone="neutral" className="font-mono">
          <Server className="h-2.5 w-2.5" />
          {run.repo}
        </Badge>
      )}
      {active && <CancelButton runId={runId} requested={run?.cancel_requested} />}
      {!active && <ResumeButton runId={runId} status={run?.status} />}
      {retriable && <RetryButton runId={runId} />}
    </div>
  );
}

function RunToolbar({ runId, run }: { runId: string; run: Run | undefined }) {
  return (
    <div className="flex flex-wrap items-center gap-2">
      <StatusBadge status={run?.status ?? "queued"} />
      {run?.workflow === "plan" && (
        <Badge tone="info" className="uppercase">
          Plan workflow
        </Badge>
      )}
      <CopyIdButton runId={runId} />
      {run && (
        <span className="text-xs text-ink-faint">started {relativeTime(run.created_at)}</span>
      )}
      <RunActions runId={runId} run={run} />
    </div>
  );
}

function RunMeta({ run }: { run: Run }) {
  return (
    <>
      {run.issue && (
        <span className="flex items-center gap-1">
          <Hash className="h-3 w-3" />
          {run.issue}
        </span>
      )}
      {run.branch && (
        <span className="flex items-center gap-1 font-mono">
          <GitBranch className="h-3 w-3" />
          {run.branch}
        </span>
      )}
      {run.commit_sha && (
        <span className="font-mono text-emerald-300/80">{shortSha(run.commit_sha)}</span>
      )}
      <span>Excepted quality findings: {run.excepted_findings ?? 0}</span>
      {run.plan && (
        <details className="group w-full">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1 transition hover:text-ink-muted">
            <ScrollText className="h-3 w-3" />
            plan
          </summary>
          <pre className="mt-2 max-h-48 w-full overflow-y-auto whitespace-pre-wrap rounded-lg border border-midnight-700/60 bg-midnight-950/70 p-2.5 font-mono text-xs leading-relaxed text-ink-muted">
            {run.plan}
          </pre>
        </details>
      )}
    </>
  );
}

function RunOutcome({ run }: { run: Run }) {
  if (run.error) {
    return (
      <div className="mt-2.5 flex items-start gap-2 rounded-lg border border-rose-500/25 bg-rose-500/[0.07] px-2.5 py-2 text-xs text-rose-200">
        <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        <span className="whitespace-pre-wrap">{run.error}</span>
      </div>
    );
  }
  if (!run.summary) return null;
  return (
    <div className="mt-2.5 flex items-start gap-2 rounded-lg border border-emerald-500/20 bg-emerald-500/[0.06] px-2.5 py-2 text-xs text-emerald-200/90">
      <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" />
      <span className="whitespace-pre-wrap">{run.summary}</span>
    </div>
  );
}

function SummaryCard({ runId, run }: { runId: string; run: Run | undefined }) {
  return (
    <div className="surface relative overflow-hidden px-4 py-3.5">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-glow/50 to-transparent" />
      <RunToolbar runId={runId} run={run} />

      <h1 className="mt-2 text-[15px] font-medium leading-snug text-ink sm:text-base">
        {run?.task ?? "Loading run…"}
      </h1>

      <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-faint">
        {run && <RunMeta run={run} />}
      </div>

      {run && <RunOutcome run={run} />}
    </div>
  );
}

function ConnectionStatus({ connection }: { connection: Connection }) {
  const live = connection === "live";
  const waiting = connection === "reconnecting" ? "reconnecting…" : "connecting…";
  return (
    <>
      <span
        aria-hidden
        className={cn(
          "h-1.5 w-1.5 rounded-full",
          live
            ? "animate-pulse bg-emerald-400 shadow-[0_0_6px_1px_rgba(52,211,153,0.6)]"
            : "bg-amber-400",
        )}
      />
      <span className="text-xs text-ink-faint">
        {live ? "live — tracks the run as it moves" : waiting}
      </span>
    </>
  );
}

// A report exists once the quality gate has found something, and stays.
function hasQualityReport(events: RunEvent[]): boolean {
  return events.some(
    (event) =>
      event.type === "phase.finished" &&
      event.data.phase === "quality" &&
      event.data.passed === false &&
      event.data.unavailable !== true,
  );
}

function PipelineCard({
  runId,
  run,
  events,
  connection,
}: {
  runId: string;
  run: Run | undefined;
  events: RunEvent[];
  connection: Connection;
}) {
  return (
    <div className="surface shrink-0 px-3 py-3">
      <div className="mb-2 flex items-center gap-2 px-1">
        <span className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Pipeline
        </span>
        <ConnectionStatus connection={connection} />
      </div>
      <PhaseGraph events={events} run={run} />
      {hasQualityReport(events) && (
        <a
          href={qualityReportUrl(runId)}
          download={`quality-report-${shortId(runId)}.txt`}
          className="mt-2 flex w-fit items-center gap-1.5 rounded-lg border border-midnight-700/60 px-3 py-2 text-xs font-medium text-ink-muted transition hover:text-ink"
        >
          <Download className="h-3.5 w-3.5" />
          Download quality report
        </a>
      )}
    </div>
  );
}

function TabButton({
  selected,
  onSelect,
  children,
}: {
  selected: boolean;
  onSelect: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onSelect}
      className={cn(
        "flex flex-1 items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-xs font-medium transition",
        selected ? "bg-control text-ink shadow-glow-sm" : "text-ink-faint hover:text-ink-muted",
      )}
    >
      {children}
    </button>
  );
}

function TabBar({
  tab,
  onSelect,
  changedFiles,
}: {
  tab: Tab;
  onSelect: (tab: Tab) => void;
  changedFiles: number;
}) {
  return (
    <div className="flex items-center gap-1 rounded-xl border border-midnight-700/60 bg-midnight-950/50 p-1">
      <TabButton selected={tab === "stream"} onSelect={() => onSelect("stream")}>
        <ListTree className="h-3.5 w-3.5" />
        Stream
      </TabButton>
      <TabButton selected={tab === "changes"} onSelect={() => onSelect("changes")}>
        <GitCompareArrows className="h-3.5 w-3.5" />
        Changes
        {changedFiles > 0 && (
          <span className="rounded-full border border-midnight-600/60 bg-midnight-800/70 px-1.5 text-xs text-ink-muted">
            {changedFiles}
          </span>
        )}
      </TabButton>
    </div>
  );
}

/** Brings waiting decisions into view on small screens. */
function AttentionButton({ count }: { count: number }) {
  const focusAttention = () => {
    document.getElementById("attention")?.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-[calc(72px+env(safe-area-inset-bottom))] z-30 flex justify-center px-4 lg:hidden">
      <button
        type="button"
        onClick={focusAttention}
        className="pointer-events-auto flex items-center gap-2 rounded-full border border-amber-300/50 bg-amber-400 px-4 py-2.5 text-xs font-semibold text-amber-950 shadow-[0_8px_30px_-6px_rgba(251,191,36,0.6)] active:translate-y-px"
      >
        <MessageSquareDot className="h-4 w-4 animate-pulse" />
        {count} {count === 1 ? "decision" : "decisions"} waiting — answer
      </button>
    </div>
  );
}

/** The cards a run only has once it reaches a pull request or a plan. */
function RunResultCards({ run }: { run: Run | undefined }) {
  if (!run) return null;
  return (
    <>
      {(run.pr_number || run.pr_url) && <PullRequestCard run={run} />}
      {run.workflow === "plan" && <IssuesCard run={run} />}
    </>
  );
}

function RunView({ runId }: { runId: string }) {
  const runQuery = useRun(runId);
  const interrupts = useRunInterrupts(runId);
  const diff = useDiff(runId);
  const { events, connection } = useRunEvents(runId);
  const [tab, setTab] = useState<Tab>("stream");

  const run = runQuery.data;
  const pending = (interrupts.data ?? []).filter((item) => item.status === "pending");

  return (
    <div className="page-shell space-y-3">
      <Link
        to="/"
        className="inline-flex items-center gap-1.5 text-xs font-medium text-ink-faint transition hover:text-ink-muted"
      >
        <ArrowLeft className="h-3.5 w-3.5" />
        All runs
      </Link>

      <SummaryCard runId={runId} run={run} />

      <RunResultCards run={run} />

      {pending.length > 0 && (
        <div id="attention" className="scroll-mt-20">
          <InterruptPanel interrupts={interrupts.data ?? []} scope="run" />
        </div>
      )}

      <PipelineCard runId={runId} run={run} events={events} connection={connection} />

      <TabBar tab={tab} onSelect={setTab} changedFiles={diff.data?.files.length ?? 0} />

      <div className="flex h-[58vh] min-h-[340px] flex-col">
        {tab === "stream" ? (
          <LogStream events={events} connection={connection} />
        ) : (
          <DiffPanel diff={diff.data} run={run} loading={diff.isLoading} />
        )}
      </div>

      {pending.length > 0 && <AttentionButton count={pending.length} />}
    </div>
  );
}

export default function RunPage() {
  const { runId } = useParams<{ runId: string }>();
  if (!runId) return <Navigate to="/" replace />;
  return <RunView runId={runId} />;
}
