import { Link } from "react-router-dom";
import { CloudOff, Inbox as InboxIcon, PlugZap, ShieldCheck } from "lucide-react";
import { InterruptPanel } from "../components/InterruptPanel";
import { useConfig, useInbox } from "../hooks/useRuns";
import { Button } from "../components/ui/button";

export default function InboxPage() {
  const inbox = useInbox();
  const config = useConfig();
  const pending = inbox.data ?? [];
  const ready = config.data?.ready ?? true;

  return (
    <div className="page-shell space-y-3">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-midnight-600/70 bg-control shadow-glow-sm">
          <InboxIcon className="h-[18px] w-[18px] text-glow-soft" />
        </div>
        <div className="min-w-0 flex-1">
          <h1 className="text-lg font-semibold tracking-tight text-ink">Inbox</h1>
          <p className="text-[11px] text-ink-faint">
            Everything across the factory that is waiting on you.
          </p>
        </div>
        <span
          className={
            pending.length > 0
              ? "flex h-6 min-w-[1.5rem] items-center justify-center rounded-full bg-amber-400 px-1.5 text-[11px] font-bold text-amber-950 shadow-[0_0_12px_1px_rgba(251,191,36,0.5)]"
              : "flex h-6 min-w-[1.5rem] items-center justify-center rounded-full border border-midnight-600/60 bg-midnight-800/60 px-1.5 text-[11px] font-semibold text-ink-faint"
          }
        >
          {pending.length}
        </span>
      </div>

      {!ready && (
        <Link
          to="/settings/connectors"
          className="surface flex items-center gap-3 border border-amber-400/25 px-4 py-3 text-[11.5px] text-amber-100/90 transition hover:bg-amber-400/[0.05]"
        >
          <PlugZap className="h-4 w-4 shrink-0 text-amber-300" />
          <span className="min-w-0 flex-1">
            The factory is disconnected, so nothing can pause for you yet. Activate it in connectors.
          </span>
          <span className="shrink-0 font-medium">Open connectors</span>
        </Link>
      )}

      {inbox.isError ? (
        <div className="surface flex flex-col items-center gap-2 px-4 py-10 text-center">
          <CloudOff className="h-6 w-6 text-rose-300" />
          <p className="text-[12px] text-ink-muted">Backend unreachable</p>
          <Button variant="outline" size="sm" className="mt-1" onClick={() => { void inbox.refetch(); }}>
            Retry
          </Button>
        </div>
      ) : pending.length === 0 && inbox.isSuccess ? (
        <div className="surface flex flex-col items-center gap-2 px-5 py-12 text-center">
          <ShieldCheck className="h-7 w-7 text-emerald-400/80" />
          <p className="text-[13px] font-medium text-ink">You're all caught up</p>
          <p className="max-w-xs text-[11px] leading-relaxed text-ink-faint">
            When an agent asks a question or a graph decision needs a human, it lands here and
            the factory pauses.
          </p>
        </div>
      ) : (
        <InterruptPanel interrupts={pending} scope="inbox" />
      )}
    </div>
  );
}
