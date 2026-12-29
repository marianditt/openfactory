import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  ArrowUpCircle,
  Bot,
  CheckCircle2,
  GitBranch,
  Loader2,
  PlugZap,
  RefreshCw,
  Rocket,
  Settings2,
} from "lucide-react";
import { api } from "../lib/api";
import { useConfig } from "../hooks/useRuns";
import type { SystemVersion } from "../lib/types";

function CardLink(link: {
  to: string;
  icon: typeof Settings2;
  title: string;
  description: string;
  meta?: string;
}) {
  const { to, icon: Icon, title, description, meta } = link;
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
            <span className="rounded-full border border-midnight-600/60 bg-midnight-900/70 px-1.5 py-px text-xs text-ink-faint">
              {meta}
            </span>
          ) : null}
        </div>
        <p className="mt-0.5 text-xs leading-relaxed text-ink-faint">{description}</p>
      </div>
      <ArrowRight className="h-4 w-4 shrink-0 text-ink-faint" />
    </Link>
  );
}

const stripV = (value: string) => value.replace(/^v/, "");

/** Polls until the backend answers as `target`; null when that takes too long. */
async function waitForVersion(target: string | null): Promise<string | null> {
  const deadline = Date.now() + 5 * 60_000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 2500));
    try {
      const health = await api.health();
      if (!target || stripV(health.version) === target) return health.version;
    } catch {
      /* the old backend is gone; the new one is not up yet */
    }
  }
  return null;
}

/** The installed version, and upgrading it. */
function useSystemUpgrade() {
  const [system, setSystem] = useState<SystemVersion | null>(null);
  const [phase, setPhase] = useState<"idle" | "upgrading" | "done">("idle");
  const [message, setMessage] = useState<string | null>(null);

  useEffect(() => {
    api.systemVersion().then(setSystem).catch(() => setSystem(null));
  }, []);

  const upgrade = async () => {
    if (phase === "upgrading") return;
    setMessage(null);
    setPhase("upgrading");
    try {
      const started = await api.upgradeStack();
      // The upgrade helper replaces the backend serving this request; poll
      // until the new version answers (the in-between requests just fail).
      const target = started.target ? stripV(started.target) : null;
      const version = await waitForVersion(target);
      if (version === null) {
        setPhase("idle");
        setMessage("The upgrade takes longer than usual. This page reconnects when it is done.");
        return;
      }
      setPhase("done");
      setMessage(`OpenFactory ${version} is running.`);
      api.systemVersion().then(setSystem).catch(() => undefined);
    } catch (error) {
      setPhase("idle");
      setMessage(error instanceof Error ? error.message : "the upgrade could not be started");
    }
  };

  return { system, phase, message, upgrade };
}

function ReleaseStatus({
  upgrading,
  latest,
  updateAvailable,
}: {
  upgrading: boolean;
  latest: string | null;
  updateAvailable: boolean | undefined;
}) {
  if (upgrading) {
    return (
      <span className="inline-flex items-center gap-1.5 text-amber-200/90">
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
        Upgrading{latest ? ` to ${latest}` : ""} — this page reconnects when it is done.
      </span>
    );
  }
  if (updateAvailable && latest) {
    return (
      <span className="inline-flex items-center gap-1.5 text-amber-200/90">
        <ArrowUpCircle className="h-3.5 w-3.5" />
        {latest} is available
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1.5 text-ink-faint">
      <RefreshCw className="h-3 w-3" />
      {latest ? `${latest} is the latest release` : "Could not look for updates"}
    </span>
  );
}

function SystemCard() {
  const { system, phase, message, upgrade } = useSystemUpgrade();
  const current = system?.current ? `v${stripV(system.current)}` : "unknown";
  const latest = system?.latest ? `v${stripV(system.latest)}` : null;

  return (
    <section className="surface p-4">
      <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
        System
      </h2>
      <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
        <span className="inline-flex items-center gap-1.5 text-ink-muted">
          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-300/80" />
          Running <span className="font-medium text-ink">{current}</span>
        </span>
        <ReleaseStatus
          upgrading={phase === "upgrading"}
          latest={latest}
          updateAvailable={system?.update_available}
        />
        {phase !== "upgrading" && system?.update_available ? (
          <button
            type="button"
            onClick={() => { void upgrade(); }}
            className="ml-auto rounded-lg border border-glow/40 bg-glow/10 px-2.5 py-1 text-xs font-medium text-glow-soft transition hover:bg-glow/20"
          >
            Upgrade
          </button>
        ) : null}
      </div>
      {message ? (
        <p className="mt-2 text-xs leading-relaxed text-ink-faint">{message}</p>
      ) : (
        <p className="mt-2 text-xs leading-relaxed text-ink-faint">
          An upgrade restarts OpenFactory and takes about a minute. Your runs and settings are kept.
        </p>
      )}
    </section>
  );
}

function PageHeading() {
  return (
    <div className="flex items-center gap-3">
      <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-midnight-600/70 bg-control shadow-glow-sm">
        <Settings2 className="h-[18px] w-[18px] text-glow-soft" />
      </div>
      <div>
        <h1 className="text-lg font-semibold tracking-tight text-ink">Settings</h1>
        <p className="text-xs text-ink-faint">
          Your accounts, your repository, and how the agents work.
        </p>
      </div>
    </div>
  );
}

export default function SettingsPage() {
  const config = useConfig();
  const data = config.data;

  return (
    <div className="page-shell space-y-3">
      <PageHeading />

      {data && !data.ready && (
        <CardLink
          to="/setup"
          icon={Rocket}
          title="Finish the setup"
          description="Connect an AI account and a repository to start your first run."
        />
      )}

      <div className="grid gap-2">
        <CardLink
          to="/settings/accounts"
          icon={PlugZap}
          title="AI accounts"
          description="Connect the accounts your agents work with, and see how much is left."
          meta={data?.account_connected ? "Connected" : undefined}
        />
        <CardLink
          to="/settings/repository"
          icon={GitBranch}
          title="Repository"
          description="What the factory works on, and the checks a change must pass."
          meta={data?.repo_default ?? undefined}
        />
        <CardLink
          to="/settings/agents"
          icon={Bot}
          title="Agents"
          description="Choose the quality level, or the models of each agent."
        />
      </div>

      <SystemCard />
    </div>
  );
}
