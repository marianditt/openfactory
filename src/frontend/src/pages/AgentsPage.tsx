import { useState } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, Bot, Cpu, Loader2, Workflow } from "lucide-react";
import { useAgents, useConfig, useSetAgentModel } from "../hooks/useRuns";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import type { AgentInfo } from "../lib/types";
import { cn } from "../lib/cn";

const WORKFLOW_GROUPS: {
  id: string;
  label: string;
  description: string;
  agents: string[];
}[] = [
  {
    id: "implement",
    label: "Implement workflow",
    description:
      "Turns a task into code changes, checks, and a pull request. The orchestrator is the hub: it routes each round — the tester writes falsifying tests, the implementer codes, and when both are done it decides the commit with its message, version impact, and MR title — while the reviewer gates the result.",
    agents: ["orchestrator", "tester", "implementer", "reviewer"],
  },
  {
    id: "plan",
    label: "Plan workflow",
    description: "Interviews the idea and files one labeled issue per planned item.",
    agents: ["planner"],
  },
];

function AgentModelPicker({ agent, ready }: { agent: AgentInfo; ready: boolean }) {
  const setModel = useSetAgentModel();
  // Everything the picker can offer: the backend's catalog (the connector's
  // live listing merged with OpenCode's published one) plus the bindings in
  // force. The union here keeps the current choice selectable even when the
  // backend's own catalog fetch came back short.
  const options = Array.from(
    new Set([agent.model.current, agent.model.default, ...agent.model.available]),
  );
  const [selected, setSelected] = useState(agent.model.current);
  // A refetch can retire the selected id from the catalog; fall back to the
  // current binding so the select never renders a value it cannot show.
  const choice = options.includes(selected) ? selected : agent.model.current;
  const dirty = choice !== agent.model.current;

  return (
    <div className="flex flex-wrap items-center gap-2 px-3 py-2">
      <Cpu className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
      <span className="text-[11px] text-ink-faint">model</span>
      <span className={cn("font-mono text-[11px]", agent.model.current === agent.model.default ? "text-ink-muted" : "text-glow-soft")}>
        {agent.model.current}
        {agent.model.current === agent.model.default ? <span className="text-ink-faint"> (default)</span> : null}
      </span>
      <div className="ml-auto flex items-center gap-2">
        <select
          value={choice}
          onChange={(event) => setSelected(event.target.value)}
          disabled={setModel.isPending || !ready}
          className="max-w-[260px] rounded-lg border border-midnight-600/60 bg-midnight-950 px-2 py-1 font-mono text-[11px] text-ink-muted outline-none transition focus:border-glow/60 disabled:opacity-40"
        >
          {options.map((model) => (
            <option key={model} value={model}>{model}</option>
          ))}
        </select>
        <Button size="sm" variant={dirty ? "primary" : "outline"} disabled={!ready || !dirty || setModel.isPending} onClick={() => setModel.mutate({ name: agent.name, model: choice })}>
          {setModel.isPending ? <><Loader2 className="h-3.5 w-3.5 animate-spin" /> Checking</> : "Check & use"}
        </Button>
      </div>
      {setModel.error && <p className="w-full text-[11px] text-rose-300">Not saved — {(setModel.error).message}</p>}
      <p className="w-full text-[10px] text-ink-faint/70">
        {!ready ? "Activate the factory in connectors before changing an agent model." : "Every model the connector offers is listed. Check & use verifies the choice against the API key before it is saved."}
      </p>
    </div>
  );
}

function AgentCard({ agent, ready }: { agent: AgentInfo; ready: boolean }) {
  return (
    <div className="rounded-xl border border-midnight-700/50 bg-midnight-950/40">
      <div className="flex items-center gap-2 border-b border-midnight-700/40 px-3 py-2">
        <Bot className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="font-mono text-[11px] text-ink">{agent.name}</span>
        <span className="text-[10px] text-ink-faint">built-in skill · read-only</span>
      </div>
      <AgentModelPicker agent={agent} ready={ready} />
      <details className="border-t border-midnight-700/40">
        <summary className="cursor-pointer px-3 py-2 text-[10px] uppercase tracking-wider text-ink-faint hover:text-ink-muted">Skill</summary>
        <pre className="max-h-64 overflow-y-auto whitespace-pre-wrap border-t border-midnight-700/40 px-3 py-2.5 font-mono text-[10.5px] leading-relaxed text-ink-muted">{agent.skill}</pre>
      </details>
    </div>
  );
}

export default function AgentsPage() {
  const config = useConfig();
  const agents = useAgents();
  const list = agents.data ?? [];
  const byName = new Map(list.map((a) => [a.name, a]));

  return (
    <div className="page-shell space-y-3">
      <Link to="/settings" className="inline-flex items-center gap-1.5 text-[11px] font-medium text-ink-faint transition hover:text-ink-muted">
        <ArrowLeft className="h-3.5 w-3.5" /> Settings
      </Link>
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-midnight-600/70 bg-control shadow-glow-sm">
          <Bot className="h-[18px] w-[18px] text-glow-soft" />
        </div>
        <div className="min-w-0 flex-1">
          <h1 className="text-lg font-semibold tracking-tight text-ink">Agents</h1>
          <p className="text-[11px] text-ink-faint">Agents are organized by workflow. Model is selected per agent.</p>
        </div>
      </div>

      {agents.isLoading && <div className="surface px-4 py-3 text-[11px] text-ink-faint">Loading agents…</div>}
      {agents.error && <div className="surface px-4 py-3 text-[11px] text-rose-300">{(agents.error).message}</div>}

      {WORKFLOW_GROUPS.map((group) => {
        const groupAgents = group.agents.map((name) => byName.get(name)).filter(Boolean) as AgentInfo[];
        return (
          <section key={group.id} className="surface overflow-hidden">
            <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
              <Workflow className="h-3.5 w-3.5 text-glow-soft/80" />
              <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">{group.label}</span>
              <Badge tone="accent" className="ml-auto">{groupAgents.length}</Badge>
            </div>
            <div className="space-y-3 p-3">
              <p className="text-[11px] leading-relaxed text-ink-faint">{group.description}</p>
              {groupAgents.length === 0 ? (
                <div className="rounded-lg border border-midnight-700/50 bg-midnight-950/40 px-3 py-3 text-[11px] text-ink-faint">No agent configured for this workflow.</div>
              ) : (
                groupAgents.map((agent) => <AgentCard key={agent.name} agent={agent} ready={config.data?.ready ?? false} />)
              )}
            </div>
          </section>
        );
      })}

      {/* Any other agents not in known workflow groups */}
      {list.filter((a) => !WORKFLOW_GROUPS.some((g) => g.agents.includes(a.name))).length > 0 && (
        <section className="surface overflow-hidden">
          <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
            <Workflow className="h-3.5 w-3.5 text-glow-soft/80" />
            <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">Other agents</span>
          </div>
          <div className="space-y-3 p-3">
            {list.filter((a) => !WORKFLOW_GROUPS.some((g) => g.agents.includes(a.name))).map((agent) => (
              <AgentCard key={agent.name} agent={agent} ready={config.data?.ready ?? false} />
            ))}
          </div>
        </section>
      )}
    </div>
  );
}
