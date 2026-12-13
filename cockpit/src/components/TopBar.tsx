import { Link } from "react-router-dom";
import { Activity, Boxes, PlugZap, ShieldAlert, ShieldCheck, Sparkles } from "lucide-react";
import type { PublicConfig } from "../lib/types";
import { cn } from "../lib/cn";

export function TopBar({
  config,
  pending,
}: {
  config?: PublicConfig;
  pending: number;
}) {
  return (
    <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center gap-3 border-b border-midnight-700/60 bg-void/80 px-3 backdrop-blur-xl sm:px-5">
      <Link to="/" className="flex items-center gap-2.5">
        <div className="relative flex h-8 w-8 items-center justify-center rounded-xl border border-glow/40 bg-gradient-to-br from-midnight-600 to-midnight-900 shadow-glow">
          <Boxes className="h-4 w-4 text-glow-soft" />
          <div className="absolute inset-0 rounded-xl bg-glow/10 blur-md" />
        </div>
        <div className="leading-tight">
          <div className="flex items-baseline gap-2">
            <span className="text-[14px] font-semibold tracking-tight text-ink glow-text">
              OpenFactory
            </span>
            <span className="hidden rounded-full border border-midnight-600/60 px-1.5 py-px text-[9px] font-medium uppercase tracking-[0.18em] text-ink-faint sm:inline">
              m0
            </span>
          </div>
          <div className="hidden text-[10px] uppercase tracking-[0.22em] text-ink-faint sm:block">
            agentic development OS
          </div>
        </div>
      </Link>

      <div className="ml-auto flex items-center gap-1.5 sm:gap-2">
        <div className="hidden items-center gap-2 rounded-lg border border-midnight-700/70 bg-midnight-900/60 px-2.5 py-1.5 text-[11px] text-ink-muted shadow-glow-sm md:flex">
          <Sparkles className="h-3.5 w-3.5 text-glow-soft" />
          <span className="text-ink-faint">model</span>
          <span className="font-mono text-ink">{config?.model ?? "…"}</span>
        </div>

        {config && !config.ready ? (
          <Link
            to="/setup"
            className="hidden items-center gap-2 rounded-lg border border-amber-400/35 bg-amber-400/10 px-2.5 py-1.5 text-[11px] text-amber-200 shadow-glow-sm transition hover:bg-amber-400/15 xl:flex"
          >
            <PlugZap className="h-3.5 w-3.5" />
            <span>not activated</span>
          </Link>
        ) : (
          <div className="hidden items-center gap-2 rounded-lg border border-midnight-700/70 bg-midnight-900/60 px-2.5 py-1.5 text-[11px] text-ink-muted shadow-glow-sm xl:flex">
            <ShieldCheck className="h-3.5 w-3.5 text-emerald-300/80" />
            <span>{config ? `sandboxed ${config.agent_runtime}` : "sandboxed runtime"}</span>
          </div>
        )}

        <Link
          to="/inbox"
          aria-label={
            pending > 0 ? `${pending} decisions waiting` : "Inbox — nothing waiting"
          }
          className={cn(
            "flex items-center gap-2 rounded-lg border px-2.5 py-1.5 text-[11px] font-medium transition-all",
            pending > 0
              ? "border-amber-400/40 bg-amber-400/10 text-amber-200 shadow-[0_0_22px_-8px_rgba(251,191,36,0.65)] hover:bg-amber-400/20"
              : "border-midnight-700/70 bg-midnight-900/60 text-ink-muted hover:border-midnight-600/80 hover:text-ink",
          )}
        >
          {pending > 0 ? (
            <ShieldAlert className="h-3.5 w-3.5 animate-pulse" />
          ) : (
            <Activity className="h-3.5 w-3.5 text-emerald-400/80" />
          )}
          <span className="hidden sm:inline">
            {pending > 0 ? "needs you" : "all clear"}
          </span>
          {pending > 0 && (
            <span className="flex h-4 min-w-[1rem] items-center justify-center rounded-full bg-amber-400 px-1 text-[9px] font-bold leading-none text-amber-950">
              {pending > 9 ? "9+" : pending}
            </span>
          )}
        </Link>
      </div>
    </header>
  );
}
