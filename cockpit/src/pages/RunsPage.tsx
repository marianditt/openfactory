import { Link, useNavigate } from "react-router-dom";
import { ArrowRight, CloudOff, ShieldAlert, Sparkles } from "lucide-react";
import { Composer } from "../components/Composer";
import { RunList } from "../components/RunList";
import { useConfig, useInbox, useRuns } from "../hooks/useRuns";
import { Button } from "../components/ui/button";

export default function RunsPage() {
  const navigate = useNavigate();
  const runs = useRuns();
  const config = useConfig();
  const inbox = useInbox();
  const pending = inbox.data?.length ?? 0;

  return (
    <div className="page-shell space-y-3">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-ink">Dispatch</h1>
          <p className="text-[11px] text-ink-faint">
            {config.data?.fake_agent ? "deterministic agent" : "sandboxed OpenCode"} · one job at a time
          </p>
        </div>
        {config.data && (
          <span className="hidden items-center gap-1.5 rounded-full border border-midnight-600/60 bg-midnight-900/60 px-2.5 py-1 text-[10px] font-mono text-ink-muted sm:flex">
            <Sparkles className="h-3 w-3 text-glow-soft" />
            {config.data.model_connector}
          </span>
        )}
      </div>

      {pending > 0 && (
        <Link
          to="/inbox"
          className="flex items-center gap-3 rounded-xl border border-amber-400/35 bg-amber-400/[0.09] px-3.5 py-3 text-amber-200 shadow-[0_0_28px_-12px_rgba(251,191,36,0.7)] transition hover:bg-amber-400/[0.14]"
        >
          <ShieldAlert className="h-5 w-5 shrink-0 animate-pulse" />
          <div className="min-w-0 flex-1 leading-tight">
            <p className="text-[13px] font-semibold">
              {pending} {pending === 1 ? "decision" : "decisions"} need you
            </p>
            <p className="text-[11px] text-amber-200/70">
              The factory is paused until you answer.
            </p>
          </div>
          <ArrowRight className="h-4 w-4 shrink-0" />
        </Link>
      )}

      <Composer onCreated={(run) => navigate(`/runs/${run.id}`)} />

      {runs.isError ? (
        <div className="surface flex flex-col items-center gap-2 px-4 py-10 text-center">
          <CloudOff className="h-6 w-6 text-rose-300" />
          <p className="text-[12px] text-ink-muted">Backend unreachable</p>
          <p className="text-[11px] text-ink-faint">
            Start it with <span className="font-mono">make dev-backend</span>
          </p>
          <Button variant="outline" size="sm" className="mt-1" onClick={() => runs.refetch()}>
            Retry
          </Button>
        </div>
      ) : (
        <RunList
          runs={runs.data ?? []}
          selectedId={null}
          onSelect={(id) => navigate(`/runs/${id}`)}
        />
      )}
    </div>
  );
}
