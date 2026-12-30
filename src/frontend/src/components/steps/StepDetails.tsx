// What an open step shows: what it was given, what happened, what it left,
// and what its agent remembers.
import { useEffect, type ReactNode } from "react";
import { isOpenStep, useActivity } from "../../hooks/useSteps";
import { mentions, phaseLabel, placeOf } from "../../lib/steps";
import type { Activity, Run, Step } from "../../lib/types";
import { ErrorText } from "../ui/section";
import { ActivityList } from "./ActivityList";
import { FileRow, OutputFiles } from "./StepFiles";
import { StepMemory } from "./StepMemory";

/** The run that a step belongs to, for links to its other steps. */
export interface StepContext {
  runId: string;
  run: Run | undefined;
  steps: Step[];
  onOpen: (step: number) => void;
}

function Part({ title, empty, children }: { title: string; empty?: string | false; children?: ReactNode }) {
  return (
    <section aria-label={title} className="space-y-1.5">
      <h3 className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">{title}</h3>
      {empty ? <p className="text-xs text-ink-faint">{empty}</p> : children}
    </section>
  );
}

/** A link to the other step that wrote or received a file. */
export function StepLink({ context, number, prefix }: { context: StepContext; number: number; prefix: string }) {
  const step = context.steps.find((other) => other.number === number);
  if (!step) return null;
  return (
    <button
      type="button"
      onClick={() => context.onOpen(number)}
      className="text-xs text-glow-soft underline decoration-glow/40 underline-offset-2"
    >
      {prefix} {number} · {phaseLabel(step.phase, context.run?.workflow)}
    </button>
  );
}

function Input({ context, step, entries }: { context: StepContext; step: Step; entries: Activity[] | null }) {
  // Only an agent reads files itself, and only a finished one has read all it will.
  const judged = step.attempts.length > 0 && !isOpenStep(step) ? entries : null;
  return step.received.map((file) => (
    <FileRow
      key={file}
      context={context}
      step={step}
      file={file}
      note={judged && !mentions(judged, file) ? "possibly not read" : ""}
    >
      <StepLink context={context} number={placeOf(file).step} prefix="from step" />
    </FileRow>
  ));
}

/** Why a step shows no activity; empty while it may only be loading. */
function silence(step: Step, { entries, loaded, error }: ReturnType<typeof useActivity>): string {
  const quiet = loaded && !error && entries.length === 0 && step.attempts.length === 0;
  return quiet ? "Nothing was recorded." : "";
}

export function StepDetails({
  context,
  step,
  signal,
  onGrow,
}: {
  context: StepContext;
  step: Step;
  signal: number;
  onGrow: () => void;
}) {
  const activity = useActivity(context.runId, step, signal);
  const { entries, loaded, error } = activity;
  useEffect(onGrow, [onGrow, entries.length]);
  const [memory] = step.files.filter((file) => file.endsWith("/memory.md"));
  const own = step.files.filter((file) => file !== memory);
  const nothing = isOpenStep(step) ? "Nothing yet." : "It left no files.";

  return (
    <div className="space-y-4 border-t border-midnight-700/40 px-3 py-3">
      <Part title="Input" empty={step.received.length === 0 && "It was given no files."}>
        <Input context={context} step={step} entries={loaded && !error ? entries : null} />
      </Part>
      <Part title="Activity" empty={silence(step, activity)}>
        <ErrorText error={error} />
        <ActivityList entries={entries} attempts={step.attempts} />
      </Part>
      <Part title="Output" empty={own.length === 0 && nothing}>
        <OutputFiles context={context} step={step} files={own} />
      </Part>
      <Part title="Memory" empty={!memory && "It has no memory."}>
        {memory && <StepMemory context={context} step={step} file={memory} />}
      </Part>
    </div>
  );
}
