// A message as labelled fields. Fields without a value are left out.
import type { ReactNode } from "react";
import { cn } from "../../lib/cn";
import { clockTime, duration } from "../../lib/format";
import type { Command, StepResult } from "../../lib/types";
import { FormattedContent } from "../FormattedContent";
import { Badge } from "../ui/badge";
import { PlainText } from "./PlainText";

type Fields = Record<string, unknown>;

export interface Message extends Fields {
  type: string;
  from: string;
  time: string;
}

const TYPES = new Set(["task", "question", "answer", "result", "plan", "commit"]);
// Shown in the heading, or only there to find a problem again.
const HIDDEN = new Set(["type", "step", "from", "time", "status", "commands", "kind", "fingerprint"]);
const CODE = new Set(["source", "signature", "command"]);

const STATUSES = {
  ok: ["Done", "success"],
  failed: ["Failed", "danger"],
  unavailable: ["Could not run", "warning"],
  skipped: ["Skipped", "neutral"],
} as const;

/** The message in a file's text, or null when it holds none. */
export function messageOf(text: string): Message | null {
  try {
    const value = JSON.parse(text) as Message | null;
    const complete = value && TYPES.has(value.type) && typeof value.from === "string";
    return complete && (value.type !== "result" || Array.isArray(value.commands)) ? value : null;
  } catch {
    return null;
  }
}

function labelOf(key: string): string {
  const words = key.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

function isEmpty(value: unknown): boolean {
  return value === null || value === undefined || value === "" || (Array.isArray(value) && value.length === 0);
}

/** A value that fits on one line with its label. */
function isShort(value: unknown): boolean {
  return typeof value === "string" ? value.length < 40 : typeof value !== "object";
}

function isLines(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((line) => typeof line === "string");
}

function Value({ name, value }: { name: string; value: unknown }): ReactNode {
  const lines = isLines(value) ? value.join("\n") : value;
  if (typeof lines === "string") {
    return CODE.has(name) ? <PlainText text={lines} /> : <FormattedContent content={lines} />;
  }
  if (Array.isArray(lines)) {
    return (
      <ul className="space-y-1.5">
        {lines.map((item: unknown, index) => (
          <li key={index} className="border-l-2 border-midnight-600 pl-2">
            <Value name={name} value={item} />
          </li>
        ))}
      </ul>
    );
  }
  if (lines && typeof lines === "object") return <FieldList fields={lines as Fields} />;
  return String(lines);
}

function FieldList({ fields }: { fields: Fields }) {
  const shown = Object.entries(fields).filter(([key, value]) => !HIDDEN.has(key) && !isEmpty(value));
  return (
    <dl className="space-y-1.5">
      {shown.map(([key, value]) => (
        <div key={key} className={cn("min-w-0", isShort(value) && "flex gap-1.5")}>
          <dt className="shrink-0 text-xs text-ink-faint">{labelOf(key)}</dt>
          <dd className="min-w-0 break-words text-ink-muted">
            <Value name={key} value={value} />
          </dd>
        </div>
      ))}
    </dl>
  );
}

/** "7 passed, 2 skipped" or "1 of 4 failed"; empty when the tests do not explain how it ended. */
function testOutcome({ exit_code, tests }: Command): string {
  if (!tests || tests.total === 0 || (tests.failed === 0 && exit_code !== 0)) return "";
  const { total, failed, skipped } = tests;
  const ran = failed > 0 ? `${failed} of ${total} failed` : `${total - skipped} passed`;
  return skipped > 0 ? `${ran}, ${skipped} skipped` : ran;
}

function outcome(command: Command): string {
  const tests = testOutcome(command);
  if (tests) return tests;
  if (command.exit_code === 0) return "Passed";
  // Without an exit code, a command that ran was stopped for taking too long.
  return command.exit_code === null && command.seconds !== null ? "Took too long" : "Failed";
}

function Commands({ commands }: { commands: Command[] }) {
  return (
    <ul className="space-y-1.5">
      {commands.map((command, index) => (
        <li key={index}>
          <p className="break-words text-ink">{command.name}</p>
          <p className={command.exit_code === 0 ? "text-ink-faint" : "text-rose-300"}>
            {outcome(command)}
            {command.seconds !== null && ` · ${duration(command.seconds)}`}
          </p>
          <p className="break-all font-mono text-ink-faint">{command.command}</p>
        </li>
      ))}
    </ul>
  );
}

function ResultParts({ result }: { result: StepResult }) {
  const [label, tone] = STATUSES[result.status] ?? [result.status, "neutral"];
  return (
    <>
      <Badge tone={tone}>{label}</Badge>
      {result.commands.length > 0 && <Commands commands={result.commands} />}
    </>
  );
}

export function StepMessage({ message }: { message: Message }) {
  return (
    <div className="space-y-2">
      <p className="text-xs text-ink-faint">
        {labelOf(message.type)} from the {message.from.replaceAll("_", " ")} at {clockTime(message.time)}
      </p>
      {message.type === "result" && <ResultParts result={message as unknown as StepResult} />}
      <FieldList fields={message} />
    </div>
  );
}
