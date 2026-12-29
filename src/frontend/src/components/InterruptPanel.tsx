import { CircleCheck, MessageSquareDot } from "lucide-react";
import type { Interrupt } from "../lib/types";
import { cn } from "../lib/cn";
import { InterruptCard } from "./InterruptCard";

type Scope = "run" | "inbox";

function PanelHeading({ scope, count }: { scope: Scope; count: number }) {
  return (
    <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
      <MessageSquareDot className="h-3.5 w-3.5 text-amber-300/90" />
      <span className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
        {scope === "run" ? "Needs your input" : "Waiting for you"}
      </span>
      <span
        className={cn(
          "ml-auto rounded-full border px-1.5 py-px text-xs",
          count > 0
            ? "border-amber-400/30 bg-amber-400/10 text-amber-300"
            : "border-midnight-600/60 bg-midnight-800/60 text-ink-faint",
        )}
      >
        {count} pending
      </span>
    </div>
  );
}

function NothingPending({ scope }: { scope: Scope }) {
  return (
    <div className="flex flex-col items-center gap-2 rounded-xl border border-midnight-700/50 bg-midnight-900/40 px-4 py-7 text-center">
      <CircleCheck className="h-5 w-5 text-emerald-400/70" />
      <p className="text-xs text-ink-faint">
        {scope === "run" ? "Nothing needs your input." : "No pending questions across runs."}
      </p>
    </div>
  );
}

export function InterruptPanel({ interrupts, scope }: { interrupts: Interrupt[]; scope: Scope }) {
  const pending = interrupts.filter((interrupt) => interrupt.status === "pending");

  return (
    <section className="surface overflow-hidden">
      <PanelHeading scope={scope} count={pending.length} />

      <div className="space-y-2.5 p-3">
        {pending.length === 0 ? (
          <NothingPending scope={scope} />
        ) : (
          pending.map((interrupt) => (
            <InterruptCard
              key={interrupt.id}
              interrupt={interrupt}
              showRunLink={scope === "inbox"}
            />
          ))
        )}
      </div>
    </section>
  );
}
