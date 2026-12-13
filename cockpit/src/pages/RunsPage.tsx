import { Link, useNavigate } from "react-router-dom";
import { ArrowRight, CloudOff, PlugZap, ShieldAlert, Sparkles } from "lucide-react";
import { Composer } from "../components/Composer";
import { RunList } from "../components/RunList";
import { useConfig, useInbox, useRuns } from "../hooks/useRuns";
import { Button } from "../components/ui/button";

function SetupPrompt() {
  return (
    <div className="surface relative overflow-hidden px-4 py-5">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-amber-400/60 to-transparent" />
      <div className="flex items-start gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-amber-400/30 bg-amber-400/10">
          <PlugZap className="h-5 w-5 text-amber-300" />
        </div>
        <div className="min-w-0 flex-1">
          <p className="text-[13px] font-semibold text-ink">Activate the factory to dispatch</p>
          <p className="mt-1 text-[11.5px] leading-relaxed text-ink-muted">
            Connect a repository and an agent runtime in the cockpit. Predefined agents,
            models, and runs stay disabled until both are ready.
          </p>
        </div>
        <Link to="/setup">
          <Button variant="primary" size="sm">
            Open setup
            <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        </Link>
      </div>
    </div>
  );
}

export default function RunsPage() {
  const navigate = useNavigate();
  const runs = useRuns();
  const config = useConfig();
  const inbox = useInbox();
  const pending = inbox.data?.length ?? 0;
  const ready = config.data?.ready ?? false;

  return (
    <div className="page-shell space-y-3">
      <div className="flex items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-ink">Dispatch</h1>
          <p className="text-[11px] text-ink-faint">
            {ready
              ? `sandboxed ${config.data?.agent_runtime ?? "agent"} · ${config.data?.model ?? "…"} · one job at a time`
              : "connect a repository and an agent runtime to start"}
          </p>
        </div>
        {config.data && ready && (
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

      {config.data && !ready ? (
        <SetupPrompt />
      ) : (
        <Composer onCreated={(run) => navigate(`/runs/${run.id}`)} />
      )}

      {runs.isError ? (
        <div className="surface flex flex-col items-center gap-2 px-4 py-10 text-center">
          <CloudOff className="h-6 w-6 text-rose-300" />
          <p className="text-[12px] text-ink-muted">Backend unreachable</p>
          <p className="text-[11px] text-ink-faint">
            Start it with <span className="font-mono">openfactory up</span>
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
