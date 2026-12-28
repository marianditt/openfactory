import { useState } from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import { CircleDot, ExternalLink, Inbox, Loader2 } from "lucide-react";
import type { IssueInfo } from "../lib/types";
import { cn } from "../lib/cn";
import { ConfirmDialog } from "./ui/dialog";

/**
 * The issue entry point's list: the connected repository's open issues.
 *
 * Selecting an issue asks first, then starts an implement run for it. Only the number is
 * sent — the workflow pulls the issue's content with the backend-owned
 * token and makes it the agent prompt, and the PR it opens statically
 * closes the issue on merge. Neither is this list's to decide.
 */
export function IssuePicker({
  issues,
  pending,
  onPick,
}: {
  issues: UseQueryResult<IssueInfo[]>;
  pending: boolean;
  onPick: (issue: IssueInfo) => void;
}) {
  // Newest first: issue numbers rise with creation.
  const open = [...(issues.data ?? [])].sort((a, b) => b.number - a.number);
  const [asking, setAsking] = useState<IssueInfo | null>(null);

  return (
    <div>
      <p className="mb-2 text-[13px] leading-relaxed text-ink-faint">
        Your agents work on the issue you pick. Nothing is merged without your review.
      </p>

      {issues.isLoading && (
        <div className="flex items-center justify-center gap-2 rounded-lg border border-midnight-700/50 bg-midnight-950/60 px-3 py-6 text-xs text-ink-faint">
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
          Loading open issues…
        </div>
      )}

      {issues.isError && (
        <div className="rounded-lg border border-rose-500/25 bg-rose-500/[0.06] px-3 py-4 text-center text-xs text-rose-200">
          {issues.error?.message ?? "Could not load the repository's issues."}
        </div>
      )}

      {issues.isSuccess && open.length === 0 && (
        <div className="flex flex-col items-center gap-2 rounded-lg border border-midnight-700/50 bg-midnight-950/60 px-3 py-6 text-center">
          <Inbox className="h-5 w-5 text-ink-faint" />
          <p className="text-xs text-ink-faint">No open issues to pick.</p>
        </div>
      )}

      {issues.isSuccess && open.length > 0 && (
        <div className="max-h-[55dvh] space-y-2 overflow-y-auto pr-0.5 sm:max-h-80">
          {open.map((issue) => (
            <div key={issue.number} className="group relative">
              <button
                type="button"
                disabled={pending}
                onClick={() => setAsking(issue)}
                className={cn(
                  "flex min-h-14 w-full items-start gap-2.5 rounded-xl border border-midnight-700/50 bg-midnight-900/40 px-3 py-2.5 text-left transition",
                  issue.url && "pr-12",
                  pending ? "opacity-60" : "hover:border-glow/40 hover:bg-midnight-850/70",
                )}
              >
                <CircleDot className="mt-0.5 h-4 w-4 shrink-0 text-glow-soft" />
                <span className="min-w-0 flex-1">
                  <span className="line-clamp-2 break-words text-sm leading-snug text-ink-muted group-hover:text-ink">
                    {issue.title}
                  </span>
                  <span className="mt-1 flex flex-wrap items-center gap-1.5 text-xs text-ink-faint">
                    <span className="font-mono">#{issue.number}</span>
                    {issue.labels.slice(0, 3).map((label) => (
                      <span
                        key={label}
                        className="rounded-full border border-midnight-600/60 bg-midnight-800/70 px-1.5 py-px text-xs"
                      >
                        {label}
                      </span>
                    ))}
                  </span>
                </span>
              </button>
              {issue.url && (
                <a
                  href={issue.url}
                  target="_blank"
                  rel="noreferrer"
                  title="Open the issue on GitHub"
                  aria-label={`Open issue #${issue.number} on GitHub`}
                  className="absolute right-1 top-1 flex h-11 w-11 items-center justify-center rounded-md text-ink-faint transition hover:text-ink-muted"
                >
                  <ExternalLink className="h-4 w-4" />
                </a>
              )}
            </div>
          ))}
        </div>
      )}

      {asking && (
        <ConfirmDialog
          title={`Start a run for issue #${asking.number}?`}
          confirm="Start"
          onConfirm={() => onPick(asking)}
          onClose={() => setAsking(null)}
        >
          Your agents start working on “{asking.title}”. When the change is merged, the issue is closed.
        </ConfirmDialog>
      )}
    </div>
  );
}
