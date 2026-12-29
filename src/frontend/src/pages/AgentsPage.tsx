import { useEffect, useRef, useState } from "react";
import { Bot, Check, Copy, Gauge, SlidersHorizontal } from "lucide-react";
import { ModelList } from "../components/ModelList";
import { QualityPicker } from "../components/setup/QualityPicker";
import { Button } from "../components/ui/button";
import { ErrorText, PageHeader, Section } from "../components/ui/section";
import { useAgents } from "../hooks/useRuns";
import { agentTitle } from "../lib/format";
import type { AgentInfo } from "../lib/types";

function CopySkillButton({ skill }: { skill: string }) {
  const [copied, setCopied] = useState(false);

  const resetTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const mounted = useRef(true);
  const latestPress = useRef(0);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      clearTimeout(resetTimer.current);
    };
  }, []);

  async function copy() {
    const press = ++latestPress.current;
    // The window is counted from the press, so a slow write cannot extend it.
    clearTimeout(resetTimer.current);
    resetTimer.current = setTimeout(() => {
      latestPress.current++; // a write still pending is too late to show "Copied"
      setCopied(false);
    }, 2000);
    let succeeded = true;
    try {
      await navigator.clipboard.writeText(skill);
    } catch {
      succeeded = false;
    }
    // No state update after unmount, after the window closed, or from a superseded press.
    if (!mounted.current || press !== latestPress.current) return;
    setCopied(succeeded);
  }

  const Icon = copied ? Check : Copy;
  return (
    <Button type="button" variant="outline" size="sm" className="mt-2" aria-label={copied ? "Copied" : "Copy skill"} onClick={() => void copy()}>
      <Icon className="h-3.5 w-3.5" />
      {copied ? "Copied" : "Copy"}
    </Button>
  );
}

function AgentCard({ agent }: { agent: AgentInfo }) {
  return (
    <div className="space-y-2.5 rounded-xl border border-midnight-700/50 bg-midnight-950/40 p-3">
      <div>
        <h3 className="text-sm font-medium text-ink">{agentTitle(agent.name)}</h3>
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
        <CopySkillButton skill={agent.skill} />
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
