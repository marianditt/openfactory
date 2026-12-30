import type { RunEvent } from "./types";

// Folds raw run events into the entries the log shows: one per phase, gate
// step, stretch of agent activity, block of technical output, or message.
// Whatever a second event would only repeat is left out.

export type LogEntryKind = "phase" | "check" | "activity" | "output" | "message";
export type LogEntryState = "running" | "passed" | "failed";
export type LogCategory = "log" | "phase" | "other";

export interface LogDetail {
  id: string;
  label: string | null;
  content: string;
}

export interface LogEntry {
  /** The id of the event that opened the entry. */
  id: number;
  kind: LogEntryKind;
  category: LogCategory;
  /** The event type that opened the entry. */
  type: string;
  at: string;
  title: string;
  state: LogEntryState | null;
  error: boolean;
  details: LogDetail[];
}

// Fields that are bookkeeping, or repeat the headline or another entry.
const HIDDEN_FIELDS = new Set([
  "phase",
  "status",
  "passed",
  "skipped",
  "approved",
  "stream",
  "kind",
  "state",
  "check",
  "checks",
  "failed",
  "report",
  "diff",
  "issues",
  "run",
  "run_id",
  "round",
  "account",
  "model",
  "retry",
  "until",
  "tool",
  "decision",
  "delegate",
]);

const STATUS_TITLES: Record<string, string> = {
  running: "Run started",
  succeeded: "Run succeeded",
  failed: "Run failed",
  cancelled: "Run cancelled",
};

function text(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

type EventData = Record<string, unknown>;
type Handler = (event: RunEvent, message: string) => void;

function addDetail(entry: LogEntry, label: string | null, content: string) {
  entry.details.push({ id: `${entry.id}-${entry.details.length}`, label, content });
}

function isBlank(value: unknown): boolean {
  if (value === null || value === undefined || value === "") return true;
  return typeof value === "boolean" || (Array.isArray(value) && value.length === 0);
}

function factContent(value: unknown): string {
  return Array.isArray(value) && value.every((item) => typeof item === "string")
    ? value.map((item) => `- ${item}`).join("\n")
    : text(value);
}

function phaseOf(event: RunEvent): string {
  return typeof event.data.phase === "string" ? event.data.phase : "";
}

function isOutput(data: EventData): boolean {
  if (data.kind === "output" || data.stream === "stderr") return true;
  return data.stream === "checks" && !data.command;
}

class LogBuilder {
  readonly entries: LogEntry[] = [];
  private readonly events: RunEvent[];
  private readonly phases = new Map<string, LogEntry>();
  private readonly checks = new Map<string, LogEntry>();
  // Facts already listed, so a later event does not list them again.
  private readonly shown = new Set<string>();
  private readonly errors: string[] = [];
  private readonly handlers = new Map<string, Handler>([
    ["phase.started", (event, message) => this.phaseStarted(event, message)],
    ["phase.finished", (event, message) => this.phaseFinished(event, message)],
    ["log", (event, message) => this.log(event, message)],
    ["error", (event, message) => this.failure(event, message)],
    ["run.status", (event) => this.runStatus(event)],
    ["run.created", (event, message) => this.runCreated(event, message)],
    ["run.issues", (event, message) => this.runIssues(event, message)],
    ["run.pr", (event, message) => this.pullRequest(event, message)],
    ["issue.created", (event, message) => this.issueCreated(event, message)],
    ["interrupt.created", (event, message) => this.interrupted(event, message)],
    ["interrupt.answered", (event, message) => this.answered(event, message)],
  ]);

  constructor(events: RunEvent[]) {
    this.events = events;
  }

  read(event: RunEvent) {
    const message = event.message ?? "";
    const handler = this.handlers.get(event.type);
    if (handler) handler(event, message);
    else this.add(event, { title: message || event.type });
  }

  private has(type: string): boolean {
    return this.events.some((event) => event.type === type);
  }

  private add(event: RunEvent, entry: Partial<LogEntry> & { title: string }): LogEntry {
    const created: LogEntry = {
      id: event.id,
      kind: "message",
      category: event.type === "log" || event.type === "error" ? "log" : "other",
      type: event.type,
      at: event.created_at,
      state: null,
      error: event.level === "error" || event.type === "error",
      details: [],
      ...entry,
    };
    this.entries.push(created);
    return created;
  }

  private fields(entry: LogEntry, data: EventData, prefix = "") {
    for (const [key, value] of Object.entries(data)) {
      if ((!prefix && HIDDEN_FIELDS.has(key)) || isBlank(value)) continue;
      const nested = record(value);
      if (nested && !prefix) this.fields(entry, nested, `${key} `);
      else this.fact(entry, key, `${prefix}${key}`, factContent(value));
    }
  }

  private fact(entry: LogEntry, key: string, label: string, content: string) {
    const fact = `${key}=${content}`;
    if (this.shown.has(fact) || content === entry.title) return;
    this.shown.add(fact);
    addDetail(entry, label.replace(/_/g, " "), content);
  }

  /** Stops every indicator once the run pauses or ends. */
  private settle() {
    for (const entry of [...this.phases.values(), ...this.checks.values()]) {
      if (entry.state === "running") entry.state = null;
    }
  }

  private phaseStarted(event: RunEvent, message: string) {
    const phase = phaseOf(event);
    // A resumed pause starts its phase again; it is still the same visit.
    let entry = this.phases.get(phase);
    if (!entry) {
      for (const open of this.phases.values()) if (open.state === "running") open.state = null;
      entry = this.add(event, { kind: "phase", category: "phase", title: message });
      this.phases.set(phase, entry);
      this.fields(entry, event.data);
    }
    entry.state = "running";
  }

  private phaseFinished(event: RunEvent, message: string) {
    const phase = phaseOf(event);
    const entry =
      this.phases.get(phase) ?? this.add(event, { kind: "phase", category: "phase", title: message });
    this.phases.delete(phase);
    entry.title = message || entry.title;
    entry.error = event.data.passed === false;
    entry.state = entry.error ? "failed" : "passed";
    this.fields(entry, event.data);
  }

  private log(event: RunEvent, message: string) {
    const { data } = event;
    if (data.kind === "thinking" || data.kind === "tool") this.activity(event, message);
    else if (data.stream === "checks" && data.state) this.check(event, message);
    else if (isOutput(data)) this.output(event, message);
    else this.fields(this.add(event, { title: message }), data);
  }

  private activity(event: RunEvent, message: string) {
    let entry = this.entries[this.entries.length - 1];
    if (entry?.kind !== "activity") entry = this.add(event, { kind: "activity", title: "" });
    if (event.data.kind === "thinking") {
      entry.title = "Thinking";
      addDetail(entry, "Thinking", message);
      return;
    }
    entry.title = message;
    const input = record(event.data.input);
    addDetail(entry, message, input ? JSON.stringify(input) : "");
  }

  private check(event: RunEvent, message: string) {
    const { data } = event;
    const name = String(data.check);
    let entry = this.checks.get(name);
    if (data.state === "running" || !entry) {
      entry = this.add(event, { kind: "check", title: message });
      this.checks.set(name, entry);
      if (typeof data.command === "string") addDetail(entry, "command", data.command);
    }
    entry.title = message;
    entry.state = data.state as LogEntryState;
    entry.error = data.state === "failed";
  }

  private output(event: RunEvent, message: string) {
    const { check } = event.data;
    let entry = typeof check === "string" ? this.checks.get(check) : undefined;
    if (!entry) {
      entry = this.entries[this.entries.length - 1];
      if (entry?.kind !== "output") {
        entry = this.add(event, { kind: "output", title: "Technical output" });
      }
    }
    const last = entry.details[entry.details.length - 1];
    if (last?.label === "output") last.content += `\n${message}`;
    else addDetail(entry, "output", message);
  }

  private failure(event: RunEvent, message: string) {
    if (this.errors.some((seen) => seen.includes(message))) return;
    this.errors.push(message);
    this.settle();
    this.add(event, { title: message });
  }

  private runStatus(event: RunEvent) {
    const status = String(event.data.status);
    if (["succeeded", "failed", "cancelled", "needs_input"].includes(status)) this.settle();
    if (status === "failed" || status === "cancelled") {
      this.phases.clear();
      this.checks.clear();
    }
    const title = STATUS_TITLES[status];
    if (title && !this.repeats(event.data, status, title)) {
      this.add(event, { category: "phase", title, error: status === "failed" });
    }
  }

  /** Whether the log already says what a status line would. */
  private repeats(data: EventData, status: string, title: string): boolean {
    return (
      (data.cancel_requested === true && status !== "cancelled") ||
      (status === "failed" && this.has("error")) ||
      (status === "succeeded" &&
        this.entries.some((entry) => entry.kind === "phase" && entry.title === "Done")) ||
      this.entries[this.entries.length - 1]?.title === title
    );
  }

  private runCreated(event: RunEvent, message: string) {
    const entry = this.add(event, { title: "Run created" });
    if (message) addDetail(entry, "task", message);
  }

  private runIssues(event: RunEvent, message: string) {
    if (!this.has("issue.created")) this.add(event, { title: message });
  }

  private pullRequest(event: RunEvent, message: string) {
    const merged = this.events.some(
      (other) => other.data.phase === "merge" && other.data.closed === true,
    );
    if (!(merged && event.data.pr_state === "closed")) this.add(event, { title: message });
  }

  private issueCreated(event: RunEvent, message: string) {
    const issue = record(event.data.issue);
    const entry = this.add(event, { title: message });
    if (typeof issue?.url === "string") addDetail(entry, "url", issue.url);
  }

  private answered(event: RunEvent, message: string) {
    const entry = this.add(event, { title: `Answer: ${message}` });
    const { remark } = event.data;
    if (typeof remark === "string") addDetail(entry, "remark", remark);
  }

  private interrupted(event: RunEvent, message: string) {
    const interrupt = record(event.data.interrupt);
    // An escalation quotes the failing report, which the log already holds.
    if (interrupt?.kind === "escalation") {
      const title = text(interrupt.title ?? "Decision required");
      addDetail(this.add(event, { title }), "question", message);
    } else {
      this.add(event, { title: message });
    }
  }
}

export function buildLogEntries(events: RunEvent[]): LogEntry[] {
  const builder = new LogBuilder(events);
  for (const event of events) builder.read(event);
  // Activity carries no state of its own; see `runningEntryIds`.
  return builder.entries;
}

/**
 * The visible entries that show the running indicator, so that each running
 * state shows once: a check before its phase, and the newest activity only
 * where the filter hides the running phase.
 */
export function runningEntryIds(entries: LogEntry[], visible: LogEntry[]): ReadonlySet<number> {
  const running = visible.filter((entry) => entry.state === "running");
  const checks = running.filter((entry) => entry.kind === "check");
  const marked = checks.length > 0 ? checks : running;
  const newest = entries[entries.length - 1];
  if (
    marked.length === 0 &&
    newest?.kind === "activity" &&
    visible.includes(newest) &&
    entries.some((entry) => entry.state === "running")
  ) {
    return new Set([newest.id]);
  }
  return new Set(marked.map((entry) => entry.id));
}
