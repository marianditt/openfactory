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

export function PullRequestCard({ run }: { run: Run }) {
  const sync = useSyncPullRequest(run.id);
  const reject = useRejectPullRequest(run.id);
  const number = run.pr_number;
  const merged = run.pr_state === "merged";
  const pendingAction = sync.isPending || reject.isPending;
  const actionError = (reject.error ?? sync.error) as Error | null | undefined;

  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <GitPullRequest className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Pull request
        </span>
        <Badge tone={stateTone(run.pr_state)} className="ml-auto uppercase">
          {run.pr_state ?? "pending"}
        </Badge>
      </div>

      <div className="flex flex-wrap items-center gap-x-3 gap-y-2 px-4 py-3">
        <span className="flex min-w-0 items-center gap-2">
          {merged ? (
            <GitMerge className="h-4 w-4 shrink-0 text-emerald-300" />
          ) : (
            <GitPullRequest className="h-4 w-4 shrink-0 text-sky-300" />
          )}
          <span className="truncate font-mono text-[12px] text-ink">
            {number ? `#${number}` : "pull request"}
          </span>
        </span>

        {run.branch && (
          <span className="truncate font-mono text-[10.5px] text-ink-faint">{run.branch}</span>
        )}
        {run.merged_sha && (
          <span className="font-mono text-[10.5px] text-emerald-300/80">
            merged {shortSha(run.merged_sha)}
          </span>
        )}

        <div className="ml-auto flex items-center gap-1.5">
          {run.pr_url && (
            <a
              href={run.pr_url}
              target="_blank"
              rel="noreferrer"
              className={cn(
                "inline-flex items-center gap-1 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-2 py-1 text-[11px] text-ink-muted transition hover:text-ink",
              )}
            >
              Open
              <ExternalLink className="h-3 w-3" />
            </a>
          )}
          {run.pr_state !== "merged" && run.pr_state !== "closed" && (
            <Button
              variant="danger"
              size="sm"
              disabled={pendingAction}
              onClick={() => reject.mutate()}
              title="Close this pull request without merging"
            >
              {reject.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Ban className="h-3.5 w-3.5" />
              )}
              Reject
            </Button>
          )}
          <Button
            variant="outline"
            size="sm"
            disabled={pendingAction}
            onClick={() => sync.mutate()}
            title="Refresh pull request state"
          >
            {sync.isPending ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            Sync
          </Button>
        </div>

        {actionError && (
          <p className="w-full text-[11px] text-rose-300">{actionError.message}</p>
        )}
      </div>
    </section>
  );
}
