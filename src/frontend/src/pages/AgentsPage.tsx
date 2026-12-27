import { Bot, Gauge, SlidersHorizontal } from "lucide-react";
import { ModelList } from "../components/ModelList";
import { QualityPicker } from "../components/setup/QualityPicker";
import { ErrorText, PageHeader, Section } from "../components/ui/section";
import { useAgents } from "../hooks/useRuns";
import type { AgentInfo } from "../lib/types";

function AgentCard({ agent }: { agent: AgentInfo }) {
  return (
    <div className="space-y-2.5 rounded-xl border border-midnight-700/50 bg-midnight-950/40 p-3">
      <div>
        <h3 className="text-sm font-medium capitalize text-ink">{agent.name}</h3>
        <p className="mt-0.5 text-xs text-ink-faint">{agent.description}</p>
      </div>
      <ModelList agent={agent} />
      <details>
        <summary className="w-fit cursor-pointer text-xs text-ink-faint transition hover:text-ink-muted">
          Details
        </summary>
        <pre className="mt-2 max-h-64 overflow-y-auto whitespace-pre-wrap rounded-lg border border-midnight-700/40 p-3 font-mono text-xs leading-relaxed text-ink-muted">
          {agent.skill}
        </pre>
      </details>
    </div>
  );
}

export default function AgentsPage() {
  const agents = useAgents();
  return (
    <div className="page-shell space-y-3">
      <PageHeader icon={Bot} title="Agents" description="Who works on your runs, and with which models." />
      <Section icon={Gauge} title="Quality">
        <QualityPicker />
      </Section>
      <details className="surface overflow-hidden">
        <summary className="flex cursor-pointer items-center gap-2 px-4 py-3 text-[13px] font-medium text-ink-muted transition hover:text-ink">
          <SlidersHorizontal className="h-3.5 w-3.5 text-glow-soft/80" /> Customize
        </summary>
        <div className="space-y-3 border-t border-midnight-700/50 p-3">
          <p className="text-xs leading-relaxed text-ink-faint">
            Each agent uses its first model. When that one reaches its limit, it continues with the next.
          </p>
          {agents.isLoading && <p className="text-xs text-ink-faint">Loading agents…</p>}
          <ErrorText error={agents.error} />
          {agents.data?.map((agent) => <AgentCard key={agent.name} agent={agent} />)}
        </div>
      </details>
    </div>
  );
}
