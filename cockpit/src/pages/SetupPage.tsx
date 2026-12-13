import { useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowRight,
  CheckCircle2,
  CircleDashed,
  Cpu,
  GitBranch,
  KeyRound,
  Loader2,
  PlugZap,
  ServerCog,
  ShieldCheck,
  Unplug,
  Waypoints,
} from "lucide-react";
import {
  useConfig,
  useConnectRepository,
  useConnectRuntime,
  useDisconnectRepository,
  useDisconnectRuntime,
  useSwitchModelConnector,
} from "../hooks/useRuns";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { PublicConfig, RuntimeOption } from "../lib/types";
import { cn } from "../lib/cn";

function Requirement({
  ok,
  label,
  detail,
}: {
  ok: boolean;
  label: string;
  detail: string;
}) {
  return (
    <div className="flex items-start gap-2.5 rounded-lg border border-midnight-700/50 bg-midnight-950/40 px-3 py-2.5">
      {ok ? (
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400/90" />
      ) : (
        <CircleDashed className="mt-0.5 h-4 w-4 shrink-0 text-amber-300/90" />
      )}
      <div className="min-w-0 flex-1 leading-tight">
        <p className="text-[12px] font-medium text-ink">{label}</p>
        <p className="mt-0.5 text-[10.5px] text-ink-faint">{detail}</p>
      </div>
    </div>
  );
}

function ActivationStatus({ config }: { config: PublicConfig }) {
  return (
    <section
      className={cn(
        "surface overflow-hidden border",
        config.ready ? "border-emerald-400/25" : "border-amber-400/25",
      )}
    >
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <ShieldCheck
          className={cn(
            "h-3.5 w-3.5",
            config.ready ? "text-emerald-300" : "text-amber-300",
          )}
        />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Factory status
        </span>
        <Badge tone={config.ready ? "success" : "warning"} className="ml-auto">
          {config.ready ? "activated" : "disconnected"}
        </Badge>
      </div>
      <div className="grid gap-1.5 p-3 sm:grid-cols-2">
        <Requirement
          ok={config.runtime_connected}
          label="Agent runtime"
          detail={
            config.runtime_connected
              ? `${config.agent_runtime} is connected`
              : "Connect OpenCode with an API key"
          }
        />
        <Requirement
          ok={config.repo_connected}
          label="Repository"
          detail={
            config.repo_connected
              ? (config.repo_default ?? "connected")
              : "Connect the repository the factory works on"
          }
        />
      </div>
      {config.ready ? (
        <div className="border-t border-midnight-700/40 px-4 py-2.5 text-[11px] text-ink-faint">
          The factory is activated. You can switch the runtime, repository, or an agent's model
          at any time — no restart needed.
        </div>
      ) : (
        <div className="border-t border-midnight-700/40 px-4 py-2.5 text-[11px] text-ink-faint">
          Runs and model changes stay disabled until both are connected.
        </div>
      )}
    </section>
  );
}

function providerLabel(runtimes: RuntimeOption[]): string {
  const active = runtimes.find((runtime) => runtime.connected);
  return active?.label ?? runtimes.find((runtime) => runtime.available)?.label ?? "agent runtime";
}

function RuntimeCard({ config }: { config: PublicConfig }) {
  const connect = useConnectRuntime();
  const disconnect = useDisconnectRuntime();
  const [provider, setProvider] = useState(
    config.agent_runtime || config.runtimes.find((item) => item.available)?.name || "opencode",
  );
  const [apiKey, setApiKey] = useState("");
  const [replacing, setReplacing] = useState(false);

  const selected = config.runtimes.find((item) => item.name === provider);
  const showForm = !config.runtime_connected || replacing;

  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <ServerCog className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Agent runtime
        </span>
        <Badge
          tone={config.runtime_connected ? "success" : "neutral"}
          className="ml-auto"
        >
          {config.runtime_connected ? "connected" : "not connected"}
        </Badge>
      </div>

      <div className="space-y-3 p-3">
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
          <div className="flex-1">
            <label className="mb-1 block text-[10.5px] text-ink-faint" htmlFor="runtime-provider">
              Coding-agent runtime
            </label>
            <select
              id="runtime-provider"
              value={provider}
              onChange={(event) => setProvider(event.target.value)}
              className="h-9 w-full rounded-lg border border-midnight-600/70 bg-midnight-900/80 px-3 text-sm text-ink outline-none transition focus:border-glow/50 focus:ring-2 focus:ring-glow/20"
            >
              {config.runtimes.map((runtime) => (
                <option key={runtime.name} value={runtime.name} disabled={!runtime.available}>
                  {runtime.label}
                  {runtime.available ? "" : " (coming soon)"}
                </option>
              ))}
            </select>
          </div>
          {config.runtime_connected && (
            <div className="flex items-end gap-2">
              <Button variant="outline" size="sm" onClick={() => setReplacing((value) => !value)}>
                {replacing ? "Cancel" : "Replace key"}
              </Button>
              <Button
                variant="danger"
                size="sm"
                disabled={disconnect.isPending}
                onClick={() => disconnect.mutate(undefined)}
              >
                {disconnect.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Unplug className="h-3.5 w-3.5" />
                )}
                Disconnect
              </Button>
            </div>
          )}
        </div>

        <p className="text-[11px] leading-relaxed text-ink-faint">
          {selected?.description ??
            "The coding-agent platform the factory drives. Connecting it enables the predefined agents."}
        </p>

        {showForm && (
          <div className="space-y-2 rounded-xl border border-midnight-700/50 bg-midnight-950/40 p-3">
            <label className="block text-[10.5px] text-ink-faint" htmlFor="runtime-key">
              {selected?.label ?? "Runtime"} API key
            </label>
            <div className="flex flex-col gap-2 sm:flex-row">
              <div className="relative flex-1">
                <KeyRound className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                <Input
                  id="runtime-key"
                  type="password"
                  autoComplete="off"
                  value={apiKey}
                  onChange={(event) => setApiKey(event.target.value)}
                  placeholder="paste the runtime API key"
                  className="pl-8 font-mono text-xs"
                />
              </div>
              <Button
                variant="primary"
                disabled={!apiKey.trim() || connect.isPending || !selected?.available}
                onClick={() => {
                  connect.mutate(
                    { provider, apiKey: apiKey.trim() },
                    { onSuccess: () => setApiKey("") },
                  );
                }}
              >
                {connect.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <PlugZap className="h-4 w-4" />
                )}
                {config.runtime_connected ? "Verify & replace" : "Verify & connect"}
              </Button>
            </div>
            <p className="text-[10px] text-ink-faint/70">
              The key is checked live with a no-cost auth request, stored only in{" "}
              <span className="font-mono">.openfactory/.env</span>, and never returned by the
              API.
            </p>
          </div>
        )}

        {connect.error && (
          <p className="text-[11px] text-rose-300">{(connect.error as Error).message}</p>
        )}
        {disconnect.error && (
          <p className="text-[11px] text-rose-300">{(disconnect.error as Error).message}</p>
        )}
      </div>
    </section>
  );
}

function ModelConnectorCard({ config }: { config: PublicConfig }) {
  const switchConnector = useSwitchModelConnector();

  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <Waypoints className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Model connector
        </span>
        <Badge tone="neutral" className="ml-auto font-mono lowercase">
          {config.model_connector}
        </Badge>
      </div>

      <div className="space-y-2 p-3">
        <p className="text-[11px] leading-relaxed text-ink-faint">
          The preset the model gateway routes through — pick the one your OpenCode plan pays
          for. Switching applies the preset's endpoint and default model, then recreates only
          the gateway; the rest of the factory keeps running.
        </p>
        {config.model_connectors.map((connector) => {
          const active = connector.name === config.model_connector;
          const pending =
            switchConnector.isPending &&
            switchConnector.variables?.connector === connector.name;
          return (
            <div
              key={connector.name}
              className={cn(
                "flex items-center gap-3 rounded-lg border px-3 py-2.5",
                active
                  ? "border-emerald-400/25 bg-midnight-950/40"
                  : "border-midnight-700/50",
              )}
            >
              <div className="min-w-0 flex-1 leading-tight">
                <p className="font-mono text-[12px] text-ink">{connector.name}</p>
                <p className="mt-0.5 text-[10.5px] text-ink-faint">{connector.description}</p>
              </div>
              {active ? (
                <Badge tone="success">active</Badge>
              ) : (
                <Button
                  variant="outline"
                  size="sm"
                  disabled={switchConnector.isPending}
                  onClick={() => switchConnector.mutate({ connector: connector.name })}
                >
                  {pending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                  Use preset
                </Button>
              )}
            </div>
          );
        })}
        {switchConnector.error && (
          <p className="text-[11px] text-rose-300">
            {(switchConnector.error as Error).message}
          </p>
        )}
      </div>
    </section>
  );
}

function RepositoryCard({ config }: { config: PublicConfig }) {
  const connect = useConnectRepository();
  const disconnect = useDisconnectRepository();
  const [repo, setRepo] = useState(config.repo_default ?? "");
  const [branch, setBranch] = useState("");
  const [token, setToken] = useState("");
  const [replacing, setReplacing] = useState(false);

  const showForm = !config.repo_connected || replacing;

  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <GitBranch className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Repository
        </span>
        <Badge tone={config.repo_connected ? "success" : "neutral"} className="ml-auto">
          {config.repo_connected ? "connected" : "not connected"}
        </Badge>
      </div>

      <div className="space-y-3 p-3">
        {config.repo_connected && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-[12px] text-ink">
              {config.repo_default ?? "connected"}
            </span>
            <span className="text-[10px] text-ink-faint">via {config.repo_connector}</span>
            <div className="ml-auto flex items-center gap-2">
              <Button variant="outline" size="sm" onClick={() => setReplacing((value) => !value)}>
                {replacing ? "Cancel" : "Switch repository"}
              </Button>
              <Button
                variant="danger"
                size="sm"
                disabled={disconnect.isPending}
                onClick={() => disconnect.mutate(undefined)}
              >
                {disconnect.isPending ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Unplug className="h-3.5 w-3.5" />
                )}
                Disconnect
              </Button>
            </div>
          </div>
        )}

        {showForm && (
          <div className="space-y-2 rounded-xl border border-midnight-700/50 bg-midnight-950/40 p-3">
            <div className="grid gap-2 sm:grid-cols-2">
              <div>
                <label className="mb-1 block text-[10.5px] text-ink-faint" htmlFor="repo-name">
                  Repository
                </label>
                <Input
                  id="repo-name"
                  value={repo}
                  onChange={(event) => setRepo(event.target.value)}
                  placeholder="owner/name"
                  className="font-mono text-xs"
                />
              </div>
              <div>
                <label className="mb-1 block text-[10.5px] text-ink-faint" htmlFor="repo-branch">
                  Default branch <span className="text-ink-faint/60">(optional)</span>
                </label>
                <Input
                  id="repo-branch"
                  value={branch}
                  onChange={(event) => setBranch(event.target.value)}
                  placeholder="main"
                  className="font-mono text-xs"
                />
              </div>
            </div>
            <div>
              <label className="mb-1 block text-[10.5px] text-ink-faint" htmlFor="repo-token">
                GitHub token
              </label>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
                <Input
                  id="repo-token"
                  type="password"
                  autoComplete="off"
                  value={token}
                  onChange={(event) => setToken(event.target.value)}
                  placeholder={
                    config.github_configured ? "leave blank to keep the saved token" : "ghp_…"
                  }
                  className="pl-8 font-mono text-xs"
                />
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="text-[10px] text-ink-faint/70">
                Uses a fine-grained token with Contents and Pull requests access.
              </p>
              <Button
                variant="primary"
                disabled={
                  !repo.trim() ||
                  connect.isPending ||
                  (!config.github_configured &&
                    config.repo_connector === "github" &&
                    !token.trim())
                }
                onClick={() => {
                  connect.mutate(
                    {
                      connector: config.repo_connector,
                      repo: repo.trim(),
                      branch: branch.trim() || null,
                      token: token.trim() || null,
                    },
                    {
                      onSuccess: () => {
                        setToken("");
                        setBranch("");
                      },
                    },
                  );
                }}
              >
                {connect.isPending ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <PlugZap className="h-4 w-4" />
                )}
                {config.repo_connected ? "Verify & switch" : "Verify & connect"}
              </Button>
            </div>
          </div>
        )}

        {connect.error && (
          <p className="text-[11px] text-rose-300">{(connect.error as Error).message}</p>
        )}
        {disconnect.error && (
          <p className="text-[11px] text-rose-300">{(disconnect.error as Error).message}</p>
        )}
      </div>
    </section>
  );
}

export default function SetupPage() {
  const config = useConfig();
  const data = config.data;

  return (
    <div className="page-shell space-y-3">
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-midnight-600/70 bg-control shadow-glow-sm">
          <Cpu className="h-[18px] w-[18px] text-glow-soft" />
        </div>
        <div className="min-w-0 flex-1">
          <h1 className="text-lg font-semibold tracking-tight text-ink">Setup</h1>
          <p className="text-[11px] text-ink-faint">
            Activate this factory. The cockpit is the only place to connect it.
          </p>
        </div>
      </div>

      {config.isError && (
        <div className="surface px-4 py-3 text-[11px] text-rose-300">
          Backend unreachable — start the factory with{" "}
          <span className="font-mono">openfactory up</span>.
        </div>
      )}

      {!data && !config.isError && (
        <div className="surface flex items-center gap-2 px-4 py-3 text-[11px] text-ink-faint">
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> Reading factory status…
        </div>
      )}

      {data && (
        <>
          <ActivationStatus config={data} />
          <RuntimeCard config={data} />
          <ModelConnectorCard config={data} />
          <RepositoryCard config={data} />
          {data.ready && (
            <Link
              to="/"
              className="surface flex items-center gap-3 px-4 py-3 text-[12px] text-ink-muted transition hover:text-ink"
            >
              <CheckCircle2 className="h-4 w-4 text-emerald-400/90" />
              <span className="flex-1">
                {providerLabel(data.runtimes)} is ready. Dispatch a run or tune the model in
                Settings.
              </span>
              <ArrowRight className="h-4 w-4" />
            </Link>
          )}
        </>
      )}
    </div>
  );
}
