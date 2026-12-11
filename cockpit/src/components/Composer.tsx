import { useState } from "react";
import {
  ChevronDown,
  CornerDownLeft,
  GitBranch,
  Hash,
  Loader2,
  Sparkles,
} from "lucide-react";
import { useConfig, useCreateRun } from "../hooks/useRuns";
import type { Run } from "../lib/types";
import { Button } from "./ui/button";
import { Input, Textarea } from "./ui/input";
import { cn } from "../lib/cn";

export function Composer({ onCreated }: { onCreated: (run: Run) => void }) {
  const [task, setTask] = useState("");
  const [repo, setRepo] = useState("");
  const [issue, setIssue] = useState("");
  const [advanced, setAdvanced] = useState(false);
  const create = useCreateRun();
  const config = useConfig();
  const repoHint = config.data?.repo_default
    ? `${config.data.repo_default} (default)`
    : config.data?.repo_connector === "github"
      ? "owner/name"
      : "fixture (default)";

  const submit = () => {
    const value = task.trim();
    if (!value || create.isPending) return;
    create.mutate(
      { task: value, repo: repo.trim() || null, issue: issue.trim() || null },
      {
        onSuccess: (run) => {
          setTask("");
          onCreated(run);
        },
      },
    );
  };

  return (
    <div className="surface relative overflow-hidden">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-glow/60 to-transparent" />
      <div className="flex items-center justify-between px-4 pt-3.5">
        <div className="flex items-center gap-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          <Sparkles className="h-3.5 w-3.5 text-glow-soft" />
          New run
        </div>
        <button
          type="button"
          onClick={() => setAdvanced((value) => !value)}
          className="flex items-center gap-1 text-[11px] text-ink-faint transition hover:text-ink-muted"
        >
          connector context
          <ChevronDown className={cn("h-3 w-3 transition", advanced && "rotate-180")} />
        </button>
      </div>

      <div className="px-4 pt-3">
        <Textarea
          value={task}
          onChange={(event) => setTask(event.target.value)}
          onKeyDown={(event) => {
            if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
              event.preventDefault();
              submit();
            }
          }}
          placeholder="Describe the change you want. e.g. Add a health-check endpoint with a test."
          rows={4}
          className="border-midnight-600/60 bg-midnight-950/70"
        />

        {advanced && (
          <div className="mt-2 grid grid-cols-2 gap-2 animate-fade-up">
            <div className="relative">
              <GitBranch className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
              <Input
                value={repo}
                onChange={(event) => setRepo(event.target.value)}
                placeholder={repoHint}
                className="pl-8 font-mono text-xs"
              />
            </div>
            <div className="relative">
              <Hash className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-ink-faint" />
              <Input
                value={issue}
                onChange={(event) => setIssue(event.target.value)}
                placeholder="issue ref (optional)"
                className="pl-8 font-mono text-xs"
              />
            </div>
          </div>
        )}

        {create.error && (
          <p className="mt-2 text-xs text-rose-300">{(create.error as Error).message}</p>
        )}
      </div>

      <div className="flex items-center justify-between px-4 pb-3.5 pt-3">
        <span className="hidden items-center gap-1.5 text-[11px] text-ink-faint sm:flex">
          <kbd className="rounded border border-midnight-600/70 bg-midnight-800/80 px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
            ⌘
          </kbd>
          <kbd className="rounded border border-midnight-600/70 bg-midnight-800/80 px-1.5 py-0.5 font-mono text-[10px] text-ink-muted">
            ↵
          </kbd>
          to dispatch
        </span>
        <Button variant="primary" onClick={submit} disabled={!task.trim() || create.isPending}>
          {create.isPending ? (
            <Loader2 className="h-4 w-4 animate-spin" />
          ) : (
            <CornerDownLeft className="h-4 w-4" />
          )}
          Dispatch
        </Button>
      </div>
    </div>
  );
}
