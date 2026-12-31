// What the files and the activity of a run's steps mean to the reader.
import { agentTitle, duration } from "./format";
import { nodeOf, pipelineFor } from "./pipeline";
import type { Activity, Run, RunEvent, RunWorkflow, Step, StepAttempt } from "./types";

/** `0003-orchestrator/out/task.json` as its step's number and its own name. */
export function placeOf(file: string): { step: number; name: string } {
  return { step: Number.parseInt(file, 10), name: file.slice(file.lastIndexOf("/") + 1) };
}

export function phaseLabel(phase: string, workflow: RunWorkflow | undefined): string {
  if (phase === "human") return "Your task";
  return nodeOf(pipelineFor(workflow), phase)?.label ?? agentTitle(phase);
}

export type StepTone = "active" | "waiting" | "done" | "error" | "skipped" | "cancelled";

const OPEN_OR_ENDED: Partial<Record<Step["status"], [string, StepTone]>> = {
  running: ["running", "active"],
  waiting: ["waiting for you", "waiting"],
  failed: ["failed", "error"],
  cancelled: ["cancelled", "cancelled"],
};

const FINISHED: Record<NonNullable<Step["outcome"]>, [string, StepTone]> = {
  ok: ["done", "done"],
  failed: ["found problems", "error"],
  unavailable: ["could not run", "waiting"],
  skipped: ["skipped", "skipped"],
};

/** A step's state in words, and how it is colored. */
export function stepState(step: Step): [string, StepTone] {
  if (step.status === "waiting" && step.asks === "account") return ["waiting for an AI account", "waiting"];
  return OPEN_OR_ENDED[step.status] ?? FINISHED[step.outcome ?? "ok"];
}

/** How long a step took, or takes already. */
export function stepDuration(step: Step, now: number): string {
  const end = step.ended_at ? new Date(step.ended_at).getTime() : now;
  return duration(Math.max(0, (end - new Date(step.started_at).getTime()) / 1000));
}

const ATTEMPT_WORDS: Record<NonNullable<StepAttempt["outcome"]>, string> = {
  ok: "done",
  invalid_result: "broke a rule",
  limit: "usage limit reached",
  signed_out: "signed out",
  crashed: "failed",
  interrupted: "interrupted",
};

export function attemptText(attempt: StepAttempt): string {
  const ended = attempt.outcome ? ATTEMPT_WORDS[attempt.outcome] : "running";
  return `${attempt.account} · ${attempt.model} · ${ended}`;
}

/** An entry to show; a tool call carries its result. */
export interface ShownActivity extends Activity {
  result?: Activity;
}

/** The entries with each tool's result joined to its call. */
export function joinResults(entries: Activity[]): ShownActivity[] {
  const calls = new Map<string, ShownActivity>();
  const shown: ShownActivity[] = [];
  for (const entry of entries) {
    const key = `${entry.attempt}/${entry.call}`;
    const call = entry.kind === "tool_result" && entry.call ? calls.get(key) : undefined;
    if (call) {
      call.result = entry;
      continue;
    }
    const copy = { ...entry };
    if (copy.kind === "tool_call" && copy.call) calls.set(key, copy);
    shown.push(copy);
  }
  return shown;
}

const TARGETS = ["file_path", "path", "pattern", "command"];

/** What a tool works on, such as the file it reads. */
export function toolTarget(input: Record<string, unknown> | null): string {
  const target = TARGETS.map((key) => input?.[key]).find((value) => typeof value === "string" && value);
  return typeof target === "string" ? target.replace(/^\/workspace\//, "") : "";
}

/**
 * Whether an agent used a tool on a file it was given, or on a folder around it.
 * What a tool answered says nothing: the inbox names every file.
 */
export function opened(entries: Activity[], file: string): boolean {
  const [step, out] = file.split("/");
  const folders = [`/${step}`, `/${step}/${out}`];
  return entries
    .flatMap((entry) => Object.values(entry.input ?? {}))
    .some((value) => {
      if (typeof value !== "string") return false;
      return value.includes(file) || folders.some((folder) => value.replace(/\/$/, "").endsWith(folder));
    });
}

/** The step that the same agent did before, whose memory this one began with. */
export function previousMemory(steps: Step[], step: Step): string | null {
  const earlier = steps.filter((other) => other.phase === step.phase && other.number < step.number);
  const files = earlier.flatMap((other) => other.files.filter((file) => file.endsWith("/memory.md")));
  return files[files.length - 1] ?? null;
}

/** Queued, running, and paused runs still move; an ended one never does. */
export function canProceed(run: Run | undefined): boolean {
  return !run || ["queued", "running", "needs_input"].includes(run.status);
}

/** What happened to the run itself, outside its steps. */
export function runEvents(events: RunEvent[]): RunEvent[] {
  return events.filter(
    (event) =>
      Boolean(event.message) && (event.type.startsWith("run.") || ["log", "error"].includes(event.type)),
  );
}

export interface ChangedLine {
  type: "add" | "del" | "same";
  text: string;
}

/** The lines of `after`, with what was added to and removed from `before`. */
export function lineChanges(before: string, after: string): ChangedLine[] {
  const old = before ? before.split("\n") : [];
  const now = after ? after.split("\n") : [];
  // common[i][j]: how many lines old[i..] and now[j..] have in common, in order.
  const common = Array.from({ length: old.length + 1 }, () => new Array<number>(now.length + 1).fill(0));
  for (let i = old.length - 1; i >= 0; i--) {
    for (let j = now.length - 1; j >= 0; j--) {
      common[i][j] =
        old[i] === now[j] ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1]);
    }
  }
  const lines: ChangedLine[] = [];
  let [i, j] = [0, 0];
  while (i < old.length && j < now.length) {
    if (old[i] === now[j]) {
      lines.push({ type: "same", text: now[j] });
      i += 1;
      j += 1;
    } else if (common[i + 1][j] >= common[i][j + 1]) lines.push({ type: "del", text: old[i++] });
    else lines.push({ type: "add", text: now[j++] });
  }
  return [
    ...lines,
    ...old.slice(i).map((text) => ({ type: "del", text }) as const),
    ...now.slice(j).map((text) => ({ type: "add", text }) as const),
  ];
}

export interface TestFailure {
  name: string;
  message: string;
  details: string;
}

/** The failed tests of a JUnit file, or null when it is none. */
export function failedTests(xml: string): TestFailure[] | null {
  const parsed = new DOMParser().parseFromString(xml, "text/xml");
  if (parsed.querySelector("parsererror") || !parsed.querySelector("testsuites, testsuite")) return null;
  return [...parsed.querySelectorAll("testcase")].flatMap((test) => {
    const failure = test.querySelector("failure, error");
    if (!failure) return [];
    const [group, name] = ["classname", "name"].map((key) => test.getAttribute(key) ?? "");
    return [
      {
        name: [group, name].filter(Boolean).join(" › "),
        message: failure.getAttribute("message") ?? "",
        details: failure.textContent?.trim() ?? "",
      },
    ];
  });
}
