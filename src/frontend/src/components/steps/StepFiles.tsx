// The files of a step, each with the display of its type.
import { useMemo, useState, type ReactNode } from "react";
import { ChevronRight, ExternalLink, FileText } from "lucide-react";
import { useStepFile } from "../../hooks/useSteps";
import { stepFileUrl } from "../../lib/api";
import { cn } from "../../lib/cn";
import { parseDiff } from "../../lib/diff";
import { failedTests, placeOf } from "../../lib/steps";
import type { Step } from "../../lib/types";
import { FileSection } from "../DiffPanel";
import { FormattedContent } from "../FormattedContent";
import { ErrorText } from "../ui/section";
import { FailedTests } from "./FailedTests";
import { messageOf, StepMessage } from "./StepMessage";
import { PlainText } from "./PlainText";
import { StepLink, type StepContext } from "./StepDetails";

/** A file's text as its type is read best; anything unexpected stays plain text. */
function Displayed({ name, text }: { name: string; text: string }) {
  const message = useMemo(() => (name.endsWith(".json") ? messageOf(text) : null), [name, text]);
  const failures = useMemo(() => (name.endsWith(".xml") ? failedTests(text) : null), [name, text]);
  const diff = useMemo(() => (name.endsWith(".diff") ? parseDiff(text) : []), [name, text]);
  if (message) return <StepMessage message={message} />;
  if (failures) return <FailedTests failures={failures} />;
  if (diff.length > 0) {
    return (
      <div className="max-h-96 overflow-auto rounded-md border border-midnight-700/60 bg-midnight-950/50">
        {diff.map((file) => (
          <FileSection key={file.path} file={file} />
        ))}
      </div>
    );
  }
  if (name.endsWith(".md")) return <FormattedContent content={text} />;
  return <PlainText text={text || "(empty)"} />;
}

/** The content of one file. */
export function StepFile({ context, step, file }: { context: StepContext; step: Step; file: string }) {
  const { data, error } = useStepFile(context.runId, file, step.status);
  if (error) return <ErrorText error={error} />;
  if (data === undefined) return <p className="text-xs text-ink-faint">Loading…</p>;
  return (
    <div className="space-y-1.5 text-xs text-ink-muted">
      <Displayed name={placeOf(file).name} text={data} />
      <a
        href={stepFileUrl(context.runId, file)}
        target="_blank"
        rel="noreferrer"
        className="inline-flex items-center gap-1 text-xs text-ink-faint transition hover:text-ink-muted"
      >
        <ExternalLink className="h-3 w-3" />
        Open as plain text
      </a>
    </div>
  );
}

/** One file that opens in place, with links to the steps it connects. */
export function FileRow({
  context,
  step,
  file,
  note = "",
  opened = false,
  children,
}: {
  context: StepContext;
  step: Step;
  file: string;
  note?: string;
  opened?: boolean;
  children?: ReactNode;
}) {
  const [open, setOpen] = useState(opened);
  return (
    <div className="rounded-lg border border-midnight-700/50 px-2 py-1.5">
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
          className="flex min-w-0 items-center gap-1.5 text-left font-mono text-xs text-ink"
        >
          <ChevronRight className={cn("h-3 w-3 shrink-0 transition-transform", open && "rotate-90")} />
          <FileText className="h-3.5 w-3.5 shrink-0 text-ink-faint" />
          <span className="min-w-0 break-all">{placeOf(file).name}</span>
        </button>
        {children}
        {note && <span className="text-xs text-amber-300">{note}</span>}
      </div>
      {open && (
        <div className="mt-2">
          <StepFile context={context} step={step} file={file} />
        </div>
      )}
    </div>
  );
}

/** What a step left: its message opens by itself, and the files beside it on demand. */
export function OutputFiles({ context, step, files }: { context: StepContext; step: Step; files: string[] }) {
  const messagesFirst = [...files].sort(
    (a, b) => Number(b.endsWith(".json")) - Number(a.endsWith(".json")),
  );
  return messagesFirst.map((file) => (
    <FileRow key={file} context={context} step={step} file={file} opened={file.endsWith(".json")}>
      {context.steps
        .filter((other) => other.received.includes(file))
        .map((other) => (
          <StepLink key={other.number} context={context} number={other.number} prefix="to step" />
        ))}
    </FileRow>
  ));
}
