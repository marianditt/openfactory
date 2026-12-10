import { Activity, Boxes, Radio, ShieldCheck, Sparkles } from "lucide-react";
import type { PublicConfig } from "../lib/types";
import type { ConnectionState } from "../hooks/useRunEvents";
import { cn } from "../lib/cn";

export function TopBar({
  config,
  connection,
  pending,
}: {
  config?: PublicConfig;
  connection: ConnectionState;
  pending: number;
}) {
  return (
    <header className="relative z-20 flex h-14 shrink-0 items-center gap-4 border-b border-midnight-700/60 bg-void/70 px-5 backdrop-blur-xl">
      <div className="flex items-center gap-3">
        <div className="relative flex h-9 w-9 items-center justify-center rounded-xl border border-glow/40 bg-gradient-to-br from-midnight-600 to-midnight-900 shadow-glow">
          <Boxes className="h-4.5 w-4.5 text-glow-soft" />
          <div className="absolute inset-0 rounded-xl bg-glow/10 blur-md" />
        </div>
        <div className="leading-tight">
          <div className="flex items-baseline gap-2">
            <span className="text-[15px] font-semibold tracking-tight text-ink glow-text">
              OpenFactory
            </span>
            <span className="rounded-full border border-midnight-600/60 px-1.5 py-px text-[9px] font-medium uppercase tracking-[0.18em] text-ink-faint">
              m0
            </span>
          </div>
          <div className="text-[10px] uppercase tracking-[0.22em] text-ink-faint">
            agentic development OS
          </div>
        </div>
      </div>

      <div className="ml-auto flex items-center gap-2">
        <div className="hidden items-center gap-2 rounded-lg border border-midnight-700/70 bg-midnight-900/60 px-2.5 py-1.5 text-[11px] text-ink-muted shadow-glow-sm md:flex">
          <Sparkles className="h-3.5 w-3.5 text-glow-soft" />
          <span className="text-ink-faint">gateway</span>
          <span className="font-mono text-ink">{config?.model_connector ?? "…"}</span>
        </div>

        <div className="hidden items-center gap-2 rounded-lg border border-midnight-700/70 bg-midnight-900/60 px-2.5 py-1.5 text-[11px] text-ink-muted shadow-glow-sm md:flex">
          <ShieldCheck className="h-3.5 w-3.5 text-emerald-300/80" />
          <span>{config?.fake_agent ? "deterministic agent" : "sandboxed OpenCode"}</span>
        </div>

        <div className="flex items-center gap-2 rounded-lg border border-midnight-700/70 bg-midnight-900/60 px-2.5 py-1.5 text-[11px] shadow-glow-sm">
          <Radio
            className={cn(
              "h-3.5 w-3.5",
              connection === "live" ? "text-emerald-400" : "text-amber-400",
            )}
          />
          <span className="text-ink-muted">
            {connection === "live" ? "live" : connection === "reconnecting" ? "reconnecting" : "idle"}
          </span>
          {pending > 0 && (
            <span className="ml-1 flex items-center gap-1 rounded-full bg-amber-400/15 px-1.5 py-0.5 text-[10px] font-semibold text-amber-300">
              <Activity className="h-3 w-3" />
              {pending}
            </span>
          )}
        </div>
      </div>
    </header>
  );
}
