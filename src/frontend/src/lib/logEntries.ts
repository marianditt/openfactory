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

// An agent's result payload is left out of the log. The accepted forms mirror
// the backend's result parser; anything else is prose and stays as written.
const SENTINEL = "OPENFACTORY_RESULT:";
const FENCED_JSON = /```(?:json)?\s*(\{[\s\S]*?\})\s*```/g;

type Span = [number, number];

/**
 * Visits each character of `body` outside its strings until `visit` returns
 * true. Returns whether the scan stopped inside a string.
 */
function scanStructure(body: string, visit: (char: string, index: number) => boolean): boolean {
  let inString = false;
  for (let index = 0; index < body.length; index += 1) {
    const char = body[index];
    if (inString) {
      if (char === "\\") index += 1;
      else if (char === '"') inString = false;
    } else if (char === '"') inString = true;
    else if (visit(char, index)) break;
  }
  return inString;
}

/** The index after the object that opens `body`, if its brackets close. */
function objectEnd(body: string): number | null {
  let depth = 0;
  let end: number | null = null;
  scanStructure(body, (char, index) => {
    if (char === "{" || char === "[") depth += 1;
    else if (char === "}" || char === "]") {
      depth -= 1;
      if (depth === 0) end = index + 1;
    }
    return end !== null;
  });
  return end;
}

/** The closing brackets an incomplete object is missing, else "". */
function missingClosers(body: string): string {
  const stack: string[] = [];
  let mismatched = false;
  const inString = scanStructure(body, (char) => {
    if (char === "{" || char === "[") stack.push(char === "{" ? "}" : "]");
    else if (char === "}" || char === "]") mismatched = stack.pop() !== char;
    return mismatched;
  });
  return mismatched || inString ? "" : stack.reverse().join("");
}

/** How much of `body` is an object with a status, or null if it is none. */
function statusLength(body: string, repair: boolean): number | null {
  const decode = (source: string): number | null => {
    const end = objectEnd(source);
    if (end === null) return null;
    try {
      const value = record(JSON.parse(source.slice(0, end)));
      return value && "status" in value ? end : null;
    } catch {
      return null;
    }
  };
  const length = decode(body);
  if (length !== null || !repair) return length;
  const closers = missingClosers(body);
  return closers && decode(body + closers) !== null ? body.length : null;
}

/** As `statusLength`, also completing a truncated object when allowed. */
function payloadLength(body: string, repair: boolean): number | null {
  const whole = statusLength(body, false);
  if (whole !== null || !repair) return whole;
  const ends = [...body.matchAll(/\}/g)].map((match) => match.index + 1).slice(-4);
  for (const end of ends.reverse()) {
    if (statusLength(body.slice(0, end), true) !== null) return end;
  }
  return statusLength(body, true);
}

/** The prefix through its object with the code fence around them, if fenced. */
function fencedSpan(message: string, index: number, gap: string, end: number): Span | null {
  const before = message.slice(0, index);
  const fence = /^\s*```/.exec(message.slice(end));
  if (!fence) return null;
  const opening = /```(?:json)?[ \t]*\n\s*$/.exec(before);
  if (opening && (before.split("```").length - 1) % 2) return [opening.index, end + fence[0].length];
  return gap.includes("```") ? [index, end + fence[0].length] : null;
}

/** The prefix through its object with the backticks around them, if ticked. */
function tickedSpan(message: string, index: number, gap: string, end: number): Span | null {
  const tick = /`+[ \t]*$/.exec(message.slice(0, index));
  const closing = /^[ \t]*`+/.exec(message.slice(end));
  if (!closing || !(tick || gap.includes("`"))) return null;
  return [tick?.index ?? index, end + closing[0].length];
}

/** The prefix at `index` and its object, with the code marks around them. */
function payloadSpans(message: string, index: number, start: number, end: number): Span[] {
  const gap = message.slice(index + SENTINEL.length, start);
  // Words between the prefix and the object are prose and stay.
  if (!/^[\s`]*(?:```json\s*)?$/.test(gap)) return [[index, index + SENTINEL.length], [start, end]];
  return [
    fencedSpan(message, index, gap, end) ?? tickedSpan(message, index, gap, end) ?? [index, end],
  ];
}

/** Where the object of the prefix at `index` lies, if the parser would read it. */
function prefixedObject(message: string, index: number, last: number): Span | null {
  const after = index + SENTINEL.length;
  const start = message.indexOf("{", after);
  const next = message.indexOf(SENTINEL, after);
  if (start === -1 || (next !== -1 && next < start)) return null;
  // Only the last prefix may introduce a truncated object, as in the parser.
  const length = payloadLength(message.slice(start).trimEnd(), index === last);
  // A later prefix inside the object is the one the parser would read.
  if (length === null || (index < last && last < start + length)) return null;
  return [start, start + length];
}

function resultSpans(message: string): Span[] {
  const spans: Span[] = [...message.matchAll(FENCED_JSON)]
    .filter((match) => statusLength(match[1], false) !== null)
    .map((match) => [match.index, match.index + match[0].length]);
  const last = message.lastIndexOf(SENTINEL);
  let done = 0;
  for (let index = message.indexOf(SENTINEL); index !== -1; index = message.indexOf(SENTINEL, index + 1)) {
    if (index < done) continue;
    const found = prefixedObject(message, index, last);
    if (!found) continue;
    const [start, end] = found;
    done = end;
    spans.push(...payloadSpans(message, index, start, end));
  }
  return spans.sort((a, b) => a[0] - b[0]);
}

/** The message's prose: unchanged without a payload, empty if it is only one. */
function withoutResultPayload(message: string): string {
  const spans = resultSpans(message);
  if (spans.length === 0) return message;
  const pieces: string[] = [];
  let done = 0;
  for (const [start, end] of [...spans, [message.length, message.length]]) {
    const piece = message.slice(done, Math.max(done, start)).replace(/^(?:[ \t]*\n)+|\s+$/g, "");
    if (piece) pieces.push(piece);
    done = Math.max(done, end);
  }
  return pieces.join("\n").trim();
}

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

/** The agent's own words: tool calls and command output are not. */
function isProse({ type, data }: RunEvent): boolean {
  return type === "log" && !data.kind && data.stream !== "checks" && data.stream !== "stderr";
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
    const raw = event.message ?? "";
    const message = isProse(event) ? withoutResultPayload(raw) : raw;
    if (raw && !message) return;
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
