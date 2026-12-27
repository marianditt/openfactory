import { useState } from "react";
import {
  CircleDot,
  CornerDownLeft,
  ListChecks,
  Loader2,
  Sparkles,
  Wrench,
} from "lucide-react";
import { useCreateRun, useIssues } from "../hooks/useRuns";
import type { IssueInfo, Run, RunWorkflow } from "../lib/types";
import { IssuePicker } from "./IssuePicker";
import { Button } from "./ui/button";
import { Textarea } from "./ui/input";
import { cn } from "../lib/cn";
import { SUBMIT_KEY } from "../lib/platform";

const WORKFLOWS: {
  id: RunWorkflow;
  label: string;
  hint: string;
  Icon: typeof Wrench;
}[] = [
  {
    id: "implement",
    label: "Implement",
    hint: "Your agents write and test the change. You review it before it is merged.",
    Icon: Wrench,
  },
  {
    id: "plan",
    label: "Plan",
    hint: "Talk the idea through and get one GitHub issue per step.",
    Icon: ListChecks,
  },
];

export function Composer({ onCreated }: { onCreated: (run: Run) => void }) {
  const [task, setTask] = useState("");
  const [workflow, setWorkflow] = useState<RunWorkflow>("implement");
  const [picking, setPicking] = useState(false);
  const create = useCreateRun();
  const issues = useIssues(picking);
  const active = WORKFLOWS.find((item) => item.id === workflow) ?? WORKFLOWS[0];

  // Entry point 1 — the typed prompt. The repo is the connected default; the
  // words are all the run asks of the human.
  const submit = () => {
    const value = task.trim();
    if (!value || create.isPending) return;
    create.mutate(
      { task: value, repo: null, issue: null, workflow },
      {
        onSuccess: (run) => {
          setTask("");
          onCreated(run);
        },
      },
    );
  };

  // Entry point 3 — the selected issue. Only its number is sent; the backend
  // pulls the content with its own token and makes it the agent prompt, and
  // the resulting PR statically closes the issue on merge. Neither is the
  // cockpit's or the agent's to decide.
  const pickIssue = (issue: IssueInfo) => {
    if (create.isPending) return;
    create.mutate(
      {
        task: `Issue #${issue.number}: ${issue.title}`,
        repo: null,
        issue: String(issue.number),
        workflow: "implement",
      },
      {
        onSuccess: (run) => {
          setPicking(false);
          onCreated(run);
        },
      },
    );
  };

  return (
    <div className="surface relative overflow-hidden">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-glow/60 to-transparent" />
      <div className="flex items-center justify-between px-4 pt-3.5">
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
          <Sparkles className="h-3.5 w-3.5 text-glow-soft" />
          New run
        </div>
        <button
          type="button"
          onClick={() => setPicking((value) => !value)}
          className={cn(
            "flex items-center gap-1 text-xs transition",
            picking ? "text-glow-soft" : "text-ink-faint hover:text-ink-muted",
          )}
        >
          <CircleDot className="h-3 w-3" />
          Pick a GitHub issue
        </button>
      </div>

      <div className={cn("px-4 pt-3", picking && "pb-3.5")}>
        {picking ? (
          <IssuePicker issues={issues} pending={create.isPending} onPick={pickIssue} />
        ) : (
          <>
            <div className="mb-2 flex gap-1 rounded-lg border border-midnight-700/60 bg-midnight-950/60 p-1">
              {WORKFLOWS.map(({ id, label, hint, Icon }) => (
                <button
                  key={id}
                  type="button"
                  title={hint}
                  onClick={() => setWorkflow(id)}
                  className={cn(
                    "flex flex-1 items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-xs transition",
                    workflow === id
                      ? "bg-glow/15 text-ink shadow-[0_0_16px_-6px_rgba(111,140,255,0.6)]"
                      : "text-ink-faint hover:text-ink-muted",
                  )}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {label}
                </button>
              ))}
            </div>
            <p className="mb-2 text-xs text-ink-faint">{active.hint}</p>
            <Textarea
              value={task}
              onChange={(event) => setTask(event.target.value)}
              onKeyDown={(event) => {
                if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
                  event.preventDefault();
                  submit();
                }
              }}
              placeholder={
                workflow === "plan"
                  ? "Describe the feature idea. e.g. A reporting dashboard for run history."
                  : "Describe the change you want. e.g. Add a health-check endpoint with a test."
              }
              rows={4}
              className="border-midnight-600/60 bg-midnight-950/70"
            />
          </>
        )}

        {create.error && (
          <p className="mt-2 text-xs text-rose-300">{(create.error).message}</p>
        )}
      </div>

      {!picking && (
        <div className="flex items-center justify-between px-4 pb-3.5 pt-3">
          <span className="hidden items-center gap-1.5 text-xs text-ink-faint sm:flex">
            <kbd className="rounded border border-midnight-600/70 bg-midnight-800/80 px-1.5 py-0.5 font-mono text-xs text-ink-muted">
              {SUBMIT_KEY}
            </kbd>
            <kbd className="rounded border border-midnight-600/70 bg-midnight-800/80 px-1.5 py-0.5 font-mono text-xs text-ink-muted">
              Enter
            </kbd>
            to start
          </span>
          <Button variant="primary" onClick={submit} disabled={!task.trim() || create.isPending}>
            {create.isPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <CornerDownLeft className="h-4 w-4" />
            )}
            Start
          </Button>
        </div>
      )}
    </div>
  );
}
