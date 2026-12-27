import { useState } from "react";
import { ExternalLink, Loader2 } from "lucide-react";
import { useConfig, useConnectRepository, useDisconnectRepository } from "../../hooks/useRuns";
import type { PublicConfig } from "../../lib/types";
import { Badge } from "../ui/badge";
import { Button } from "../ui/button";
import { ConfirmDialog } from "../ui/dialog";
import { Input } from "../ui/input";
import { ErrorText } from "../ui/section";

/** GitHub's own form, with the permissions already filled in. */
function tokenUrl(repo: string): string {
  const query = new URLSearchParams({
    name: "OpenFactory",
    contents: "write",
    issues: "write",
    pull_requests: "write",
  });
  const [owner, name] = repo.split("/");
  if (owner && name) query.set("target_name", owner);
  return `https://github.com/settings/personal-access-tokens/new?${query}`;
}

function Form({ config, onConnected }: { config: PublicConfig; onConnected: () => void }) {
  const connect = useConnectRepository();
  const [repo, setRepo] = useState(config.repo_default ?? "");
  const [branch, setBranch] = useState("");
  const [token, setToken] = useState("");
  const complete = repo.trim() && (config.github_configured || token.trim());

  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        event.preventDefault();
        connect.mutate(
          {
            connector: config.repo_connector,
            repo: repo.trim(),
            branch: branch.trim() || null,
            token: token.trim() || null,
          },
          { onSuccess: onConnected },
        );
      }}
    >
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block text-xs text-ink-muted">
          GitHub repository
          <Input value={repo} onChange={(event) => setRepo(event.target.value)} placeholder="owner/name" className="mt-1" />
        </label>
        <label className="block text-xs text-ink-muted">
          Main branch (optional)
          <Input value={branch} onChange={(event) => setBranch(event.target.value)} placeholder="Found automatically" className="mt-1" />
        </label>
      </div>
      <label className="block text-xs text-ink-muted">
        GitHub access token
        <Input
          type="password"
          autoComplete="off"
          value={token}
          onChange={(event) => setToken(event.target.value)}
          placeholder={config.github_configured ? "Leave empty to keep the saved token" : "github_pat_…"}
          className="mt-1"
        />
      </label>
      <p className="text-xs leading-relaxed text-ink-faint">
        The token needs read and write access to <strong>Contents</strong>, <strong>Issues</strong>, and{" "}
        <strong>Pull requests</strong> of this repository.{" "}
        <a
          href={tokenUrl(repo.trim())}
          target="_blank"
          rel="noreferrer"
          className="inline-flex items-center gap-1 text-glow-soft hover:underline"
        >
          Create one on GitHub <ExternalLink className="h-3 w-3" />
        </a>
      </p>
      <Button type="submit" variant="primary" size="sm" disabled={!complete || connect.isPending}>
        {connect.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
        {connect.isPending ? "Checking access…" : "Connect"}
      </Button>
      <ErrorText error={connect.error} />
    </form>
  );
}

/** The repository the factory works on, and the way to connect or change it. */
export function RepositoryForm() {
  const config = useConfig().data;
  const disconnect = useDisconnectRepository();
  const [replacing, setReplacing] = useState(false);
  const [asking, setAsking] = useState(false);
  if (!config) return null;

  return (
    <>
      {config.repo_connected && (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-medium text-ink">{config.repo_default}</span>
          <Badge tone="success">Connected</Badge>
          <div className="ml-auto flex gap-2">
            <Button variant="outline" size="sm" onClick={() => setReplacing((value) => !value)}>
              {replacing ? "Cancel" : "Change"}
            </Button>
            <Button variant="outline" size="sm" disabled={disconnect.isPending} onClick={() => setAsking(true)}>
              Disconnect
            </Button>
          </div>
        </div>
      )}
      {(!config.repo_connected || replacing) && (
        <Form key={config.repo_default} config={config} onConnected={() => setReplacing(false)} />
      )}
      <ErrorText error={disconnect.error} />
      {asking && (
        <ConfirmDialog
          title="Disconnect the repository?"
          confirm="Disconnect"
          variant="danger"
          onConfirm={() => disconnect.mutate(undefined)}
          onClose={() => setAsking(false)}
        >
          No new runs can start until you connect a repository again. Your code on GitHub stays as it is.
        </ConfirmDialog>
      )}
    </>
  );
}
