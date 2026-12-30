// What an agent remembers, and what this step changed in it.
import { useMemo } from "react";
import { useStepFile } from "../../hooks/useSteps";
import { cn } from "../../lib/cn";
import { lineChanges, placeOf, previousMemory, type ChangedLine } from "../../lib/steps";
import type { Step } from "../../lib/types";
import { ErrorText } from "../ui/section";
import { FileRow } from "./StepFiles";
import { StepLink, type StepContext } from "./StepDetails";

const LINES: Record<ChangedLine["type"], [string, string, string]> = {
  add: ["+", "added", "bg-emerald-500/[0.08] text-emerald-200"],
  del: ["-", "removed", "bg-rose-500/[0.08] text-rose-200"],
  same: [" ", "", ""],
};

function Changes({ before, after }: { before: string; after: string }) {
  const lines = useMemo(() => lineChanges(before, after), [before, after]);
  const changed = lines.filter((line) => line.type !== "same" && line.text.trim());
  if (changed.length === 0) return <p className="text-xs text-ink-faint">Unchanged in this step.</p>;
  return (
    <ul aria-label="Changes to the memory" className="space-y-px font-mono text-xs">
      {changed.map((line, index) => {
        const [sign, word, tone] = LINES[line.type];
        return (
          <li key={index} aria-label={`${word}: ${line.text}`} className={cn("flex gap-2 rounded px-1.5 py-0.5", tone)}>
            <span aria-hidden>{sign}</span>
            <span className="min-w-0 whitespace-pre-wrap break-words">{line.text}</span>
          </li>
        );
      })}
    </ul>
  );
}

function Compared({ context, step, file, earlier }: { context: StepContext; step: Step; file: string; earlier: string }) {
  const before = useStepFile(context.runId, earlier, "done");
  const after = useStepFile(context.runId, file, step.status);
  if (before.error || after.error) return <ErrorText error={before.error ?? after.error} />;
  if (before.data === undefined || after.data === undefined) return null;
  return <Changes before={before.data} after={after.data} />;
}

export function StepMemory({ context, step, file }: { context: StepContext; step: Step; file: string }) {
  const earlier = previousMemory(context.steps, step);
  return (
    <>
      {earlier ? (
        <Compared context={context} step={step} file={file} earlier={earlier} />
      ) : (
        <p className="text-xs text-ink-faint">This agent&apos;s first memory in this run.</p>
      )}
      <FileRow context={context} step={step} file={file} opened={!earlier}>
        {earlier && <StepLink context={context} number={placeOf(earlier).step} prefix="before, after step" />}
      </FileRow>
    </>
  );
}
