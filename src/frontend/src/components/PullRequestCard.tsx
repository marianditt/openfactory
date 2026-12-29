import { Ban, ExternalLink, GitMerge, GitPullRequest, Loader2, RefreshCw } from "lucide-react";
import type { Run } from "../lib/types";
import { useRejectPullRequest, useSyncPullRequest } from "../hooks/useRuns";
import { shortSha } from "../lib/format";
import { cn } from "../lib/cn";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";

function stateTone(state: string | null): "success" | "info" | "warning" | "neutral" {
  if (state === "merged") return "success";
  if (state === "open") return "info";
  if (state === "closed") return "warning";
  return "neutral";
}

function PullRequestHeader({ state }: { state: string | null }) {
  return (
    <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
      <GitPullRequest className="h-3.5 w-3.5 text-glow-soft/80" />
      <span className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
        Pull request
      </span>
      <Badge tone={stateTone(state)} className="ml-auto uppercase">
        {state ?? "pending"}
      </Badge>
    </div>
  );
}

function PullRequestRefs({ run }: { run: Run }) {
  const number = run.pr_number;
  return (
    <>
      <span className="flex min-w-0 items-center gap-2">
        {run.pr_state === "merged" ? (
          <GitMerge className="h-4 w-4 shrink-0 text-emerald-300" />
        ) : (
          <GitPullRequest className="h-4 w-4 shrink-0 text-sky-300" />
        )}
        <span className="truncate font-mono text-xs text-ink">
          {number ? `#${number}` : "pull request"}
        </span>
      </span>

      {run.branch && (
        <span className="truncate font-mono text-xs text-ink-faint">{run.branch}</span>
      )}
      {run.merged_sha && (
        <span className="font-mono text-xs text-emerald-300/80">
          merged {shortSha(run.merged_sha)}
        </span>
      )}
    </>
  );
}

function OpenLink({ url }: { url: string }) {
  return (
    <a
      href={url}
      target="_blank"
      rel="noreferrer"
      className={cn(
        "inline-flex items-center gap-1 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-2 py-1 text-xs text-ink-muted transition hover:text-ink",
      )}
    >
      Open
      <ExternalLink className="h-3 w-3" />
    </a>
  );
}

interface ActionProps {
  pending: boolean;
  disabled: boolean;
  onClick: () => void;
}

function RejectButton({ pending, disabled, onClick }: ActionProps) {
  return (
    <Button
      variant="danger"
      size="sm"
      disabled={disabled}
      onClick={onClick}
      title="Close this pull request without merging"
    >
      {pending ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
      ) : (
        <Ban className="h-3.5 w-3.5" />
      )}
      Reject
    </Button>
  );
}

function SyncButton({ pending, disabled, onClick }: ActionProps) {
  return (
    <Button
      variant="outline"
      size="sm"
      disabled={disabled}
      onClick={onClick}
      title="Refresh pull request state"
    >
      {pending ? (
        <Loader2 className="h-3.5 w-3.5 animate-spin" />
      ) : (
        <RefreshCw className="h-3.5 w-3.5" />
      )}
      Sync
    </Button>
  );
}

function PullRequestActions({ run }: { run: Run }) {
  const sync = useSyncPullRequest(run.id);
  const reject = useRejectPullRequest(run.id);
  const pendingAction = sync.isPending || reject.isPending;
  const actionError = (reject.error ?? sync.error) as Error | null | undefined;
  const settled = ["merged", "closed"].includes(run.pr_state ?? "");

  return (
    <>
      <div className="ml-auto flex items-center gap-1.5">
        {run.pr_url && <OpenLink url={run.pr_url} />}
        {!settled && (
          <RejectButton
            pending={reject.isPending}
            disabled={pendingAction}
            onClick={() => reject.mutate()}
          />
        )}
        <SyncButton pending={sync.isPending} disabled={pendingAction} onClick={() => sync.mutate()} />
      </div>

      {actionError && (
        <p className="w-full text-xs text-rose-300">{actionError.message}</p>
      )}
    </>
  );
}

export function PullRequestCard({ run }: { run: Run }) {
  return (
    <section className="surface overflow-hidden">
      <PullRequestHeader state={run.pr_state} />
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
        <PullRequestRefs run={run} />
        <PullRequestActions run={run} />
      </div>
    </section>
  );
}
