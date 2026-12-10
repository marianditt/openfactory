import { Cpu, Gauge, Layers, ShieldCheck, Waypoints } from "lucide-react";
import { useConfig, useDiff, useInbox, useRun, useRunInterrupts } from "../hooks/useRuns";
import { DiffPanel } from "./DiffPanel";
import { InterruptPanel } from "./InterruptPanel";
import { Badge } from "./ui/badge";

function RuntimeCard() {
  const config = useConfig();
  const rows = [
    {
      icon: Cpu,
      label: "agent",
      value: config.data?.fake_agent ? "deterministic fake" : "opencode sandbox",
    },
    { icon: Waypoints, label: "gateway", value: config.data?.model_connector ?? "…" },
    { icon: Layers, label: "coder", value: config.data?.coder_model ?? "…" },
    { icon: Gauge, label: "planner", value: config.data?.planner_model ?? "…" },
    {
      icon: ShieldCheck,
      label: "sandbox",
      value: config.data?.sandbox_enabled ? "enabled" : "off (fake mode)",
    },
  ];
  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <Cpu className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Runtime
        </span>
        <Badge tone="accent" className="ml-auto uppercase">
          m0
        </Badge>
      </div>
      <div className="space-y-1.5 p-3">
        {rows.map((row) => (
          <div key={row.label} className="flex items-center gap-2 text-[11px]">
            <row.icon className="h-3 w-3 text-ink-faint" />
            <span className="text-ink-faint">{row.label}</span>
            <span className="ml-auto truncate font-mono text-[10px] text-ink-muted">
              {row.value}
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}

export function RightPanel({ runId }: { runId: string | null }) {
  const run = useRun(runId);
  const interrupts = useRunInterrupts(runId);
  const diff = useDiff(runId);
  const inbox = useInbox();

  if (!runId) {
    return (
      <div className="flex h-full min-h-0 flex-col gap-3 overflow-y-auto">
        <InterruptPanel interrupts={inbox.data ?? []} scope="inbox" />
        <RuntimeCard />
      </div>
    );
  }

  return (
    <div className="flex h-full min-h-0 flex-col gap-3">
      <div className="max-h-[46%] shrink-0 overflow-y-auto">
        <InterruptPanel interrupts={interrupts.data ?? []} scope="run" />
      </div>
      <div className="flex min-h-0 flex-1 flex-col">
        <DiffPanel diff={diff.data} run={run.data} loading={diff.isLoading} />
      </div>
    </div>
  );
}
