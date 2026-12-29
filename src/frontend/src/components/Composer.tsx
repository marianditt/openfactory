import { useState } from "react";
import {
  CircleDot,
  CornerDownLeft,
  ListChecks,
  Loader2,
  PenLine,
  Sparkles,
  Wrench,
} from "lucide-react";
import { useCreateRun, useIssues } from "../hooks/useRuns";
import type { IssueInfo, Run, RunWorkflow } from "../lib/types";
import { IssuePicker } from "./IssuePicker";
import { Button } from "./ui/button";
import { SubmitTextarea } from "./SubmitTextarea";
import { cn } from "../lib/cn";
import { SUBMIT_KEY } from "../lib/platform";

/** In the order the switcher shows them. */
const WORKFLOWS: {
  id: RunWorkflow;
  label: string;
  hint: string;
  Icon: typeof Wrench;
}[] = [
  {
    id: "plan",
    label: "Plan",
    hint: "Talk the idea through and get one GitHub issue per step.",
    Icon: ListChecks,
  },
  {
    id: "implement",
    label: "Implement",
    hint: "Your agents write and test the change. You review it before it is merged.",
    Icon: Wrench,
  },
];

/** One choice of a segmented control, tall enough for a thumb. */
function Segment({
  selected,
  onClick,
  Icon,
  label,
}: {
  selected: boolean;
  onClick: () => void;
  Icon: typeof Wrench;
  label: string;
}) {
  return (
    <button
      type="button"
      aria-pressed={selected}
      onClick={onClick}
      className={cn(
        "flex min-h-11 flex-1 items-center justify-center gap-1.5 rounded-md px-2 py-1.5 text-sm leading-tight transition focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-glow/45",
        selected
          ? "bg-glow/15 text-ink shadow-[0_0_16px_-6px_rgba(111,140,255,0.6)]"
          : "text-ink-faint hover:text-ink-muted",
      )}
    >
      <Icon className="h-4 w-4 shrink-0" />
      {label}
    </button>
  );
}

const SEGMENTS = "flex gap-1 rounded-lg border border-midnight-700/60 bg-midnight-950/60 p-1";
const KEY = "rounded border border-midnight-600/70 bg-midnight-800/80 px-1.5 py-0.5 font-mono text-xs text-ink-muted";

/** The two ways a run starts from here. */
function useStartRun(onCreated: (run: Run) => void) {
  const create = useCreateRun();

  // Entry point 1 — the typed prompt. The repo is the connected default; the
  // words are all the run asks of the human.
  const submit = (task: string, workflow: RunWorkflow, onStarted: () => void) => {
    const value = task.trim();
    if (!value || create.isPending) return;
    create.mutate(
      { task: value, repo: null, issue: null, workflow },
      {
        onSuccess: (run) => {
          onStarted();
          onCreated(run);
        },
      },
    );
  };

  // Entry point 3 — the selected issue. Only its number is sent; the backend
  // pulls the content with its own token and makes it the agent prompt, and
  // the resulting PR statically closes the issue on merge. Neither is the
  // cockpit's or the agent's to decide.
  const pickIssue = (issue: IssueInfo, onStarted: () => void) => {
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
          onStarted();
          onCreated(run);
        },
      },
    );
  };

  return { create, submit, pickIssue };
}

function SourceSwitch({ picking, onChange }: { picking: boolean; onChange: (picking: boolean) => void }) {
  return (
    <div role="group" aria-label="Start from" className={SEGMENTS}>
      <Segment
        selected={!picking}
        onClick={() => onChange(false)}
        Icon={PenLine}
        label="Write a prompt"
      />
      <Segment
        selected={picking}
        onClick={() => onChange(true)}
        Icon={CircleDot}
        label="Pick a GitHub issue"
      />
    </div>
  );
}

function PromptField({
  value,
  workflow,
  onChange,
  onSubmit,
}: {
  value: string;
  workflow: RunWorkflow;
  onChange: (value: string) => void;
  onSubmit: () => void;
}) {
  return (
    <SubmitTextarea
      value={value}
      onChange={onChange}
      onSubmit={onSubmit}
      placeholder={
        workflow === "plan"
          ? "Describe the feature idea. e.g. A reporting dashboard for run history."
          : "Describe the change you want. e.g. Add a health-check endpoint with a test."
      }
      rows={5}
      // 16px on phones keeps iOS from zooming in on focus.
      className="block max-h-[40dvh] border-midnight-600/60 bg-midnight-950/70 text-base sm:text-sm"
    />
  );
}

function SubmitBar({
  empty,
  pending,
  onSubmit,
}: {
  empty: boolean;
  pending: boolean;
  onSubmit: () => void;
}) {
  return (
    <div className="flex items-center justify-end gap-2 pt-0.5">
      <span className="mr-auto hidden items-center gap-1.5 text-xs text-ink-faint sm:flex">
        <kbd className={KEY}>{SUBMIT_KEY}</kbd>
        <kbd className={KEY}>Enter</kbd>
        to start
      </span>
      <Button
        variant="primary"
        onClick={onSubmit}
        disabled={empty || pending}
        className="h-12 min-w-36 text-base sm:h-11 sm:min-w-28 sm:text-sm"
      >
        {pending ? (
          <Loader2 className="h-4 w-4 animate-spin" />
        ) : (
          <CornerDownLeft className="h-4 w-4" />
        )}
        Start
      </Button>
    </div>
  );
}

export function Composer({ onCreated }: { onCreated: (run: Run) => void }) {
  const [task, setTask] = useState("");
  const [workflow, setWorkflow] = useState<RunWorkflow>("implement");
  const [picking, setPicking] = useState(false);
  const { create, submit, pickIssue } = useStartRun(onCreated);
  const issues = useIssues(picking);
  const active = WORKFLOWS.find((item) => item.id === workflow);

  // Only an implement run can start from an issue, so leaving it returns to the prompt.
  const selectWorkflow = (next: RunWorkflow) => {
    setWorkflow(next);
    if (next !== "implement") setPicking(false);
  };
  const submitTask = () => submit(task, workflow, () => setTask(""));

  return (
    <div className="surface relative overflow-hidden">
      <div className="pointer-events-none absolute inset-x-0 top-0 h-px bg-gradient-to-r from-transparent via-glow/60 to-transparent" />
      <div className="flex items-center gap-2 px-4 pt-3.5 text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">
        <Sparkles className="h-3.5 w-3.5 text-glow-soft" />
        New run
      </div>

      <div className="space-y-2.5 px-4 pb-4 pt-3">
        <div role="group" aria-label="Workflow" className={SEGMENTS}>
          {WORKFLOWS.map(({ id, label, Icon }) => (
            <Segment
              key={id}
              selected={workflow === id}
              onClick={() => selectWorkflow(id)}
              Icon={Icon}
              label={label}
            />
          ))}
        </div>
        <p className="text-[13px] leading-relaxed text-ink-faint">{active?.hint}</p>

        {workflow === "implement" && <SourceSwitch picking={picking} onChange={setPicking} />}

        {picking ? (
          <IssuePicker
            issues={issues}
            pending={create.isPending}
            onPick={(issue) => pickIssue(issue, () => setPicking(false))}
          />
        ) : (
          <PromptField value={task} workflow={workflow} onChange={setTask} onSubmit={submitTask} />
        )}

        {create.error && <p className="text-[13px] text-rose-300">{create.error.message}</p>}

        {!picking && (
          <SubmitBar empty={!task.trim()} pending={create.isPending} onSubmit={submitTask} />
        )}
      </div>
    </div>
  );
}
