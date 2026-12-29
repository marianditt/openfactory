import { useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowUpRight,
  CircleCheck,
  GitPullRequest,
  Loader2,
  MessageSquareDot,
  Send,
} from "lucide-react";
import type { Interrupt, PlanConfirmPayload } from "../lib/types";
import { FormattedContent } from "./FormattedContent";
import { useRespond } from "../hooks/useRuns";
import { agentLabel, relativeTime, shortId, until } from "../lib/format";
import { SUBMIT_KEY } from "../lib/platform";
import { cn } from "../lib/cn";
import { KindBadge } from "./StatusBadge";
import { Button } from "./ui/button";
import { Textarea } from "./ui/input";

/**
 * One field of an interrupt's payload, read defensively. The payload is
 * typed per kind, but rows written by an older backend can carry older
 * shapes — the card reads what is there and never assumes.
 */
function fieldOf(interrupt: Interrupt, key: string): unknown {
  return (interrupt.payload as unknown as Record<string, unknown>)[key];
}

function stringsOf(interrupt: Interrupt, key: string): string[] {
  const raw = fieldOf(interrupt, key);
  return Array.isArray(raw) ? raw.map(String) : [];
}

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

function InterruptCard({
  interrupt,
  showRunLink,
}: {
  interrupt: Interrupt;
  showRunLink?: boolean;
}) {
  const [answer, setAnswer] = useState("");
  const [note, setNote] = useState("");
  const respond = useRespond(interrupt.run_id);
  const prUrl = typeof fieldOf(interrupt, "pr_url") === "string"
    ? (fieldOf(interrupt, "pr_url") as string)
    : null;
  const prNumber = typeof fieldOf(interrupt, "pr_number") === "number"
    ? (fieldOf(interrupt, "pr_number") as number)
    : null;
  // Deterministic decisions (`pr_review`, `escalation`, `plan_confirm`,
  // `blocked`) are
  // answered with one of their defined choices, rendered as buttons below —
  // never free text, which the backend refuses and could otherwise be read
  // into an action. Free text is reserved for the question kinds —
  // `agent_question` and the role-tagged `clarify` — where the answer is
  // consumed by the asking agent's own session rather than matched into an
  // action. The one exception beside the choices: an escalation may carry
  // an optional note, delivered to the orchestrator on Continue.
  const isQuestion = interrupt.kind === "agent_question" || interrupt.kind === "clarify";
  const choices = isQuestion ? [] : stringsOf(interrupt, "choices");
  // The escalation's payload advertises the optional note field; older
  // backends never set it, and the card simply offers no field.
  const takesNote =
    interrupt.kind === "escalation" && fieldOf(interrupt, "prompt") === true;
  // A clarify names who asked: the answer returns to that role's session,
  // so the input says who the human is talking to.
  const asker = typeof fieldOf(interrupt, "agent") === "string"
    ? (fieldOf(interrupt, "agent") as string)
    : null;
  const retryAt = typeof fieldOf(interrupt, "retry_at") === "string"
    ? (fieldOf(interrupt, "retry_at") as string)
    : null;
  // The backend marks which choices are destructive; the styling is defined,
  // not guessed from the label text.
  const destructive = new Set(stringsOf(interrupt, "destructive"));
  // A plan confirmation lists its issues; older rows carry only the text body.
  const rawIssues = fieldOf(interrupt, "issues");
  const issues =
    interrupt.kind === "plan_confirm" && Array.isArray(rawIssues)
      ? (rawIssues as PlanConfirmPayload["issues"])
      : [];
  const rawGoal = fieldOf(interrupt, "goal");
  const goal = typeof rawGoal === "string" ? rawGoal : "";
  const rawRepo = fieldOf(interrupt, "repo");
  const repo = typeof rawRepo === "string" ? rawRepo : "the default repository";

  const submit = (value?: string) => {
    const response = (value ?? answer).trim();
    if (!response || respond.isPending) return;
    const trimmedNote = note.trim();
    respond.mutate(
      {
        interruptId: interrupt.id,
        response,
        ...(trimmedNote ? { prompt: trimmedNote } : {}),
      },
      { onSuccess: () => {
        setAnswer("");
        setNote("");
      } },
    );
  };

  return (
    <article className="relative overflow-hidden rounded-xl border border-amber-400/25 bg-gradient-to-b from-amber-400/[0.07] to-midnight-900/80 p-3.5 shadow-[0_0_28px_-12px_rgba(251,191,36,0.45)]">
      <div className="absolute inset-y-0 left-0 w-px bg-gradient-to-b from-amber-300/80 to-transparent" />
      <div className="flex items-center gap-2">
        <MessageSquareDot className="h-3.5 w-3.5 text-amber-300" />
        <KindBadge kind={interrupt.kind} />
        {showRunLink && (
          <Link
            to={`/runs/${interrupt.run_id}`}
            className="flex items-center gap-0.5 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-1.5 py-0.5 font-mono text-xs text-ink-muted transition hover:text-ink"
          >
            run {shortId(interrupt.run_id)}
            <ArrowUpRight className="h-2.5 w-2.5" />
          </Link>
        )}
        <span className="ml-auto text-xs text-ink-faint">
          {relativeTime(interrupt.created_at)}
        </span>
      </div>

      <h3 className="mt-2.5 text-[13px] font-medium leading-snug text-ink">
        {interrupt.title}
      </h3>
      {issues.length > 0 ? (
        <>
          <p className="mt-1.5 text-xs leading-relaxed text-ink-muted">
            {goal}: file {issues.length} {issues.length === 1 ? "issue" : "issues"} on {repo}?
          </p>
          <ProposedIssues issues={issues} />
        </>
      ) : (
        interrupt.body && (
          <p className="mt-1.5 whitespace-pre-wrap text-xs leading-relaxed text-ink-muted">
            {interrupt.body}
          </p>
        )
      )}

      {interrupt.kind === "blocked" && (
        <p className="mt-2 text-xs leading-relaxed text-ink-muted">
          {retryAt ? `It works again ${until(retryAt)}. ` : ""}
          <Link to="/settings/accounts" className="text-glow-soft hover:underline">
            {retryAt ? "Connect another AI account" : "Open AI accounts"}
          </Link>
          {retryAt ? " to continue now." : ", then continue the run."}
        </p>
      )}

      {prUrl && (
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
      )}

      {takesNote && (
        <div className="mt-2.5">
          <Textarea
            value={note}
            onChange={(event) => setNote(event.target.value)}
            rows={2}
            placeholder="Optional note for the agents, sent with Continue…"
            className="border-midnight-600/60 bg-midnight-950/70 text-xs"
          />
        </div>
      )}

      {choices.length > 0 && (
        <div className="mt-2.5 flex flex-wrap gap-1.5">
          {choices.map((choice) => (
            <Button
              key={choice}
              variant={destructive.has(choice) ? "danger" : "outline"}
              size="sm"
              disabled={respond.isPending}
              onClick={() => submit(choice)}
            >
              {choice}
            </Button>
          ))}
        </div>
      )}

      {isQuestion && (
        <div className="mt-2.5">
          <Textarea
            value={answer}
            onChange={(event) => setAnswer(event.target.value)}
            onKeyDown={(event) => {
              if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                event.preventDefault();
                submit();
              }
            }}
            rows={2}
            placeholder={asker ? `Answer the ${agentLabel(asker)}…` : "Answer the agent…"}
            className="border-midnight-600/60 bg-midnight-950/70 text-xs"
          />
          <div className="mt-2 flex items-center justify-between gap-2">
            <span className="hidden text-xs text-ink-faint sm:inline">{SUBMIT_KEY} + Enter to send</span>
            <Button
              size="sm"
              variant="primary"
              className="ml-auto"
              disabled={!answer.trim() || respond.isPending}
              onClick={() => submit()}
            >
              {respond.isPending ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Send className="h-3.5 w-3.5" />
              )}
              Send answer
            </Button>
          </div>
        </div>
      )}

      {respond.error && (
        <p className="mt-1.5 text-xs text-rose-300">{(respond.error).message}</p>
      )}
    </article>
  );
}

export function InterruptPanel({
  interrupts,
  scope,
}: {
  interrupts: Interrupt[];
  scope: "run" | "inbox";
}) {
  const pending = interrupts.filter((interrupt) => interrupt.status === "pending");

  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <MessageSquareDot className="h-3.5 w-3.5 text-amber-300/90" />
        <span className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
          {scope === "run" ? "Needs your input" : "Waiting for you"}
        </span>
        <span
          className={cn(
            "ml-auto rounded-full border px-1.5 py-px text-xs",
            pending.length > 0
              ? "border-amber-400/30 bg-amber-400/10 text-amber-300"
              : "border-midnight-600/60 bg-midnight-800/60 text-ink-faint",
          )}
        >
          {pending.length} pending
        </span>
      </div>

      <div className="space-y-2.5 p-3">
        {pending.length === 0 ? (
          <div className="flex flex-col items-center gap-2 rounded-xl border border-midnight-700/50 bg-midnight-900/40 px-4 py-7 text-center">
            <CircleCheck className="h-5 w-5 text-emerald-400/70" />
            <p className="text-xs text-ink-faint">
              {scope === "run" ? "Nothing needs your input." : "No pending questions across runs."}
            </p>
          </div>
        ) : (
          pending.map((interrupt) => (
            <InterruptCard
              key={interrupt.id}
              interrupt={interrupt}
              showRunLink={scope === "inbox"}
            />
          ))
        )}
      </div>
    </section>
  );
}
