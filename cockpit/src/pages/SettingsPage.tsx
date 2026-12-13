import { useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  Bot,
  Cpu,
  GitBranch,
  GitPullRequest,
  KeyRound,
  Layers,
  PlugZap,
  ServerCog,
  Settings2,
  ShieldCheck,
  Waypoints,
} from "lucide-react";
import { useAgents, useConfig, useSetAgentModel } from "../hooks/useRuns";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import type { AgentInfo } from "../lib/types";
import { cn } from "../lib/cn";

function Row({
  icon: Icon,
  label,
  value,
  tone = "default",
}: {
  icon: typeof Cpu;
  label: string;
  value: string;
  tone?: "default" | "ok";
}) {
  return (
    <div className="flex items-center gap-2.5 rounded-lg border border-midnight-700/50 bg-midnight-950/40 px-3 py-2.5">
      <Icon className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
      <span className="text-[11px] text-ink-faint">{label}</span>
      <span
        className={cn(
          "ml-auto truncate font-mono text-[11px]",
          tone === "ok" ? "text-emerald-300/90" : "text-ink-muted",
        )}
      >
        {value}
      </span>
    </div>
  );
}

function AgentModelPicker({ agent, ready }: { agent: AgentInfo; ready: boolean }) {
  const setModel = useSetAgentModel();
  const options =
    agent.model.available.length > 0 ? agent.model.available : [agent.model.current];
  const choice = options.includes(agent.model.current)
    ? agent.model.current
    : options[0];
  const [selected, setSelected] = useState(choice);
  const dirty = selected !== agent.model.current;

  return (
    <div className="flex flex-wrap items-center gap-2 px-3 py-2">
      <Cpu className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
      <span className="text-[11px] text-ink-faint">model</span>
      <span
        className={cn(
          "font-mono text-[11px]",
          agent.model.current === agent.model.default
            ? "text-ink-muted"
            : "text-glow-soft",
        )}
      >
        {agent.model.current}
        {agent.model.current === agent.model.default ? (
          <span className="text-ink-faint"> (default)</span>
        ) : null}
      </span>
      <div className="ml-auto flex items-center gap-2">
        <select
          value={selected}
          onChange={(event) => setSelected(event.target.value)}
          disabled={setModel.isPending || !ready}
          className="max-w-[220px] rounded-lg border border-midnight-600/60 bg-midnight-950 px-2 py-1 font-mono text-[11px] text-ink-muted outline-none transition focus:border-glow/60 disabled:opacity-40"
        >
          {options.map((model) => (
            <option key={model} value={model}>
              {model}
            </option>
          ))}
        </select>
        <Button
          size="sm"
          variant={dirty ? "primary" : "outline"}
          disabled={!ready || !dirty || setModel.isPending}
          onClick={() => setModel.mutate({ name: agent.name, model: selected })}
        >
          {setModel.isPending ? "Checking…" : "Check & use"}
        </Button>
      </div>
      {setModel.error && (
        <p className="w-full text-[11px] text-rose-300">
          Not saved — {(setModel.error as Error).message}
        </p>
      )}
      <p className="w-full text-[10px] text-ink-faint/70">
        {!ready
          ? "Activate the factory in setup before changing an agent model."
          : agent.model.available.length === 0
            ? "The connector's model list is unavailable right now; the current model still applies."
            : "A one-token check against the provider runs before the switch is saved."}
      </p>
    </div>
  );
}

function AgentsSection({ ready }: { ready: boolean }) {
  const agents = useAgents();
  const list = agents.data ?? [];
  if (list.length === 0) {
    return null;
  }
  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <Bot className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Agents
        </span>
        <Badge tone="accent" className="ml-auto">
          {list.length}
        </Badge>
      </div>
      <div className="space-y-3 p-3">
        {list.map((agent) => (
          <div
            key={agent.name}
            className="rounded-xl border border-midnight-700/50 bg-midnight-950/40"
          >
            <div className="flex items-center gap-2 border-b border-midnight-700/40 px-3 py-2">
              <span className="font-mono text-[11px] text-ink">{agent.name}</span>
              <span className="text-[10px] text-ink-faint">
                skill · injected into every workspace
              </span>
            </div>
            <AgentModelPicker agent={agent} ready={ready} />
            <pre className="max-h-64 overflow-y-auto whitespace-pre-wrap border-t border-midnight-700/40 px-3 py-2.5 font-mono text-[10.5px] leading-relaxed text-ink-muted">
              {agent.skill}
            </pre>
          </div>
        ))}
        <p className="px-1 text-[10px] leading-relaxed text-ink-faint/70">
          The factory is opinionated: it ships two predefined agents — the implementer of the
          coding workflow and the planner of the plan workflow. You choose the model each one
          runs on. A model switch is preflighted
          against the provider, then saved in the factory database and applied to the next
          run.
        </p>
      </div>
    </section>
  );
}

export default function SettingsPage() {
  const config = useConfig();
  const data = config.data;

  return (
    <div className="page-shell space-y-3">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-midnight-600/70 bg-control shadow-glow-sm">
          <Settings2 className="h-[18px] w-[18px] text-glow-soft" />
        </div>
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-ink">Settings</h1>
          <p className="text-[11px] text-ink-faint">
            Runtime, model, and connector status for this factory.
          </p>
        </div>
      </div>

      <Link
        to="/setup"
        className={cn(
          "surface flex items-center gap-3 border px-4 py-3 text-[11.5px] transition hover:text-ink",
          data?.ready
            ? "border-emerald-400/25 text-ink-muted"
            : "border-amber-400/25 text-amber-100/90",
        )}
      >
        <PlugZap
          className={cn(
            "h-4 w-4 shrink-0",
            data?.ready ? "text-emerald-300" : "text-amber-300",
          )}
        />
        <span className="min-w-0 flex-1">
          {data?.ready
            ? "The factory is activated. Switch the runtime or repository in setup."
            : "The factory is not activated. Connect a repository and an agent runtime in setup."}
        </span>
        <span className="shrink-0 font-medium">
          {data?.ready ? "Manage" : "Activate"}
        </span>
        <ArrowRight className="h-3.5 w-3.5 shrink-0" />
      </Link>

      <section className="surface overflow-hidden">
        <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
          <Cpu className="h-3.5 w-3.5 text-glow-soft/80" />
          <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
            Runtime
          </span>
          <Badge tone="accent" className="ml-auto uppercase">
            m1
          </Badge>
        </div>
        <div className="space-y-1.5 p-3">
          <Row
            icon={ServerCog}
            label="agent runtime"
            value={data ? `${data.agent_runtime} (sandboxed)` : "…"}
            tone={data?.runtime_connected ? "ok" : "default"}
          />
          <Row
            icon={ServerCog}
            label="agent"
            value="implementer"
            tone={data?.ready ? "ok" : "default"}
          />
          <Row icon={Waypoints} label="gateway" value={data?.model_connector ?? "…"} />
          <Row icon={Layers} label="model" value={data?.model ?? "…"} tone="ok" />
          <Row
            icon={ShieldCheck}
            label="sandbox"
            value={data ? "enabled" : "…"}
            tone={data ? "ok" : "default"}
          />
          <Row
            icon={KeyRound}
            label="model key"
            value={
              data
                ? data.model_requires_key
                  ? "required"
                  : "not required"
                : "…"
            }
            tone={data && !data.model_requires_key ? "ok" : "default"}
          />
          <Row
            icon={KeyRound}
            label="model keys"
            value={
              data
                ? data.virtual_keys
                  ? "short-lived, per invocation"
                  : "master key in sandbox"
                : "…"
            }
            tone={data?.virtual_keys ? "ok" : "default"}
          />
          <Row
            icon={GitBranch}
            label="repo connector"
            value={
              data
                ? data.repo_connector === "github" && !data.github_configured
                  ? "github (token missing)"
                  : data.repo_connector
                : "…"
            }
            tone={data?.repo_connector === "github" && data.github_configured ? "ok" : "default"}
          />
          <Row
            icon={GitBranch}
            label="default repo"
            value={data ? (data.repo_default ?? "not connected") : "…"}
            tone={data?.repo_connected ? "ok" : "default"}
          />
          <Row
            icon={GitPullRequest}
            label="pull requests"
            value={data ? (data.pr_review ? "pause for review" : "merge on completion") : "…"}
          />
          <Row
            icon={ShieldCheck}
            label="static checks"
            value={
              data
                ? data.static_check_command
                  ? data.static_check_command
                  : data.checks_auto
                    ? "auto-discovered"
                    : "off"
                : "…"
            }
            tone={data && (data.static_check_command || data.checks_auto) ? "ok" : "default"}
          />
          <Row
            icon={ShieldCheck}
            label="check escalation"
            value={
              data
                ? data.static_check_command || data.checks_auto
                  ? `${data.checks_attempts} fix attempts, then you decide`
                  : "not configured"
                : "…"
            }
          />
        </div>
      </section>

      <AgentsSection ready={data?.ready ?? false} />

      <section className="surface p-4">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          How it runs
        </h2>
        <ul className="mt-2 space-y-2 text-[11.5px] leading-relaxed text-ink-muted">
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-glow/70" />
            <span className="min-w-0 flex-1">
              Agents request a stable alias (<span className="font-mono text-ink">factory/coder</span>);
              a model connector decides what it points at.
            </span>
          </li>
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-glow/70" />
            <span className="min-w-0 flex-1">
              All model traffic goes through LiteLLM, which owns keys, retries, and fallbacks.
            </span>
          </li>
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-glow/70" />
            <span className="min-w-0 flex-1">
              Each run gets an isolated clone; the agent runs in a sandbox with no host secrets,
              and keeps one persistent session across every fix round.
            </span>
          </li>
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-glow/70" />
            <span className="min-w-0 flex-1">
              Static checks run in a gate container before committing and pushing; failures
              are reported back to the agent to fix.
            </span>
          </li>
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400/80" />
            <span className="min-w-0 flex-1">
              The factory pauses on interrupts. This cockpit is the only place to answer them.
            </span>
          </li>
        </ul>
      </section>

      <p className="px-1 text-[10px] leading-relaxed text-ink-faint/70">
        Setup lives in the cockpit. <span className="font-mono">openfactory up</span> only
        initializes, starts, and updates the stack; runtime and repository changes apply
        without a restart. Runtime details live in{" "}
        <span className="font-mono">docs/models.md</span>.
      </p>
    </div>
  );
}
