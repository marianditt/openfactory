// What an interrupt card shows of the request itself.

import { Link } from "react-router-dom";
import { ArrowUpRight, GitPullRequest } from "lucide-react";
import type { Interrupt, PlanConfirmPayload } from "../lib/types";
import { until } from "../lib/format";
import { FormattedContent } from "./FormattedContent";
import { fieldOf, listField, stringField } from "./interruptFields";

/** The proposed issues of a plan, each opening to its full formatted body. */
function ProposedIssues({ issues }: { issues: { title: string; body: string }[] }) {
  return (
    <ul className="mt-2 space-y-1.5">
      {issues.map((issue, index) => (
        <li key={index}>
          <details className="rounded-lg border border-midnight-700/60 bg-midnight-950/70">
            <summary className="cursor-pointer px-2.5 py-2 text-xs font-medium text-ink">
              {index + 1}. {issue.title}
            </summary>
            <div className="max-h-96 overflow-y-auto break-words border-t border-midnight-700/60 p-2.5 text-xs leading-relaxed text-ink-muted">
              <FormattedContent content={issue.body} />
            </div>
          </details>
        </li>
      ))}
    </ul>
  );
}

/** What is being asked: a plan's issues, or the interrupt's text body. */
export function RequestText({ interrupt }: { interrupt: Interrupt }) {
  // A plan confirmation lists its issues; older rows carry only the text body.
  const issues = (
    interrupt.kind === "plan_confirm" ? listField(interrupt, "issues") : []
  ) as PlanConfirmPayload["issues"];
  if (issues.length === 0) {
    if (!interrupt.body) return null;
    return (
      <p className="mt-1.5 whitespace-pre-wrap text-xs leading-relaxed text-ink-muted">
        {interrupt.body}
      </p>
    );
  }
  const goal = stringField(interrupt, "goal") ?? "";
  const repo = stringField(interrupt, "repo") ?? "the default repository";
  return (
    <>
      <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
        {goal}: file {issues.length} {issues.length === 1 ? "issue" : "issues"} on {repo}?
      </p>
      <ProposedIssues issues={issues} />
    </>
  );
}

export function BlockedNote({ interrupt }: { interrupt: Interrupt }) {
  if (interrupt.kind !== "blocked") return null;
  const retryAt = stringField(interrupt, "retry_at");
  return (
    <p className="mt-2 text-xs leading-relaxed text-ink-muted">
      {retryAt ? `It works again ${until(retryAt)}. ` : ""}
      <Link to="/settings/accounts" className="text-glow-soft hover:underline">
        {retryAt ? "Connect another AI account" : "Open AI accounts"}
      </Link>
      {retryAt ? " to continue now." : ", then continue the run."}
    </p>
  );
}

export function PullRequestLink({ interrupt }: { interrupt: Interrupt }) {
  const prUrl = stringField(interrupt, "pr_url");
  if (!prUrl) return null;
  const raw = fieldOf(interrupt, "pr_number");
  const prNumber = typeof raw === "number" ? raw : null;
  return (
    <a
      href={prUrl}
      target="_blank"
      rel="noreferrer"
      className="mt-2 inline-flex items-center gap-1.5 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-2 py-1 font-mono text-xs text-ink-muted transition hover:text-ink"
    >
      <GitPullRequest className="h-3.5 w-3.5 text-sky-300" />
      {prNumber ? `PR #${prNumber}` : "pull request"}
      <ArrowUpRight className="h-3 w-3" />
    </a>
  );
}
