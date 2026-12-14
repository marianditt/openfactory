import { Link } from "react-router-dom";
import {
  ArrowRight,
  Bot,
  GitBranch,
  PlugZap,
  Settings2,
  ShieldCheck,
  Workflow,
} from "lucide-react";
import { useConfig } from "../hooks/useRuns";
import { cn } from "../lib/cn";

function CardLink({
  to,
  icon: Icon,
  title,
  description,
  meta,
}: {
  to: string;
  icon: typeof Settings2;
  title: string;
  description: string;
  meta?: string;
}) {
  return (
    <Link
      to={to}
      className="surface flex items-center gap-3 px-4 py-4 text-left transition hover:border-glow/30 hover:bg-midnight-850/40"
    >
      <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl border border-midnight-600/70 bg-control shadow-glow-sm">
        <Icon className="h-4 w-4 text-glow-soft" />
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <p className="text-[13px] font-medium text-ink">{title}</p>
          {meta ? (
            <span className="rounded-full border border-midnight-600/60 bg-midnight-900/70 px-1.5 py-px text-[9px] uppercase tracking-wider text-ink-faint">
              {meta}
            </span>
          ) : null}
        </div>
        <p className="mt-0.5 text-[11px] leading-relaxed text-ink-faint">{description}</p>
      </div>
      <ArrowRight className="h-4 w-4 shrink-0 text-ink-faint" />
    </Link>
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
            Configure connectors, agents, and per-repository checks.
          </p>
        </div>
      </div>

      <Link
        to="/settings/connectors"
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
            ? "Factory activated. Manage runtime, repository, and model connector."
            : "Factory not activated. Connect a repository and an agent runtime."}
        </span>
        <span className="shrink-0 font-medium">{data?.ready ? "Manage" : "Activate"}</span>
        <ArrowRight className="h-3.5 w-3.5 shrink-0" />
      </Link>

      <div className="grid gap-2">
        <CardLink
          to="/settings/connectors"
          icon={PlugZap}
          title="Connectors"
          description="Agent runtime, model connector preset, and repository connection."
          meta={data?.ready ? "ready" : "setup"}
        />
        <CardLink
          to="/settings/agents"
          icon={Bot}
          title="Agents"
          description="Agents grouped by workflow. Choose the model per agent."
        />
        <CardLink
          to="/settings/connectors#static-checks"
          icon={ShieldCheck}
          title="Static checks"
          description="Define or discover static checks per repository. Checks run after rebase when the repo is touched."
          meta={data?.repo_default ?? "per repo"}
        />
      </div>

      <section className="surface p-4">
        <h2 className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          How it runs
        </h2>
        <ul className="mt-2 space-y-2 text-[11.5px] leading-relaxed text-ink-muted">
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-glow/70" />
            <span className="min-w-0 flex-1">
              Model is chosen per agent (implementer/planner), not globally.
            </span>
          </li>
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-glow/70" />
            <span className="min-w-0 flex-1">
              Each run rebases onto the latest base before static checks. Checks run only when the repo diff against base is non-empty.
            </span>
          </li>
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-glow/70" />
            <span className="min-w-0 flex-1">
              Static checks are configured per repository: discover common commands or edit them manually.
            </span>
          </li>
          <li className="flex gap-2">
            <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400/80" />
            <span className="min-w-0 flex-1">
              The factory pauses on interrupts; the Inbox is where you answer them.
            </span>
          </li>
        </ul>
        <div className="mt-3 flex flex-wrap gap-2 text-[10px] text-ink-faint">
          <span className="inline-flex items-center gap-1"><GitBranch className="h-3 w-3" /> repo: {data?.repo_default ?? "not connected"}</span>
          <span className="inline-flex items-center gap-1"><Workflow className="h-3 w-3" /> workflows: implement, plan</span>
        </div>
      </section>
    </div>
  );
}
