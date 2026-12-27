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

/** The index after the object that opens `body`, if its brackets close. */
function objectEnd(body: string): number | null {
  let depth = 0;
  let inString = false;
  for (let index = 0; index < body.length; index += 1) {
    const char = body[index];
    if (inString) {
      if (char === "\\") index += 1;
      else if (char === '"') inString = false;
    } else if (char === '"') inString = true;
    else if (char === "{" || char === "[") depth += 1;
    else if (char === "}" || char === "]") {
      depth -= 1;
      if (depth === 0) return index + 1;
    }
  }
  return null;
}

/** The closing brackets an incomplete object is missing, else "". */
function missingClosers(body: string): string {
  const stack: string[] = [];
  let inString = false;
  for (let index = 0; index < body.length; index += 1) {
    const char = body[index];
    if (inString) {
      if (char === "\\") index += 1;
      else if (char === '"') inString = false;
    } else if (char === '"') inString = true;
    else if (char === "{" || char === "[") stack.push(char === "{" ? "}" : "]");
    else if (char === "}" || char === "]") {
      if (stack.pop() !== char) return "";
    }
  }
  return inString ? "" : stack.reverse().join("");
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

/** The prefix at `index` and its object, with the code marks around them. */
function payloadSpans(message: string, index: number, start: number, end: number): Span[] {
  const before = message.slice(0, index);
  const after = message.slice(end);
  const gap = message.slice(index + SENTINEL.length, start);
  // Words between the prefix and the object are prose and stay.
  if (!/^[\s`]*(?:```json\s*)?$/.test(gap)) return [[index, index + SENTINEL.length], [start, end]];
  const opening = /```(?:json)?[ \t]*\n\s*$/.exec(before);
  const fence = /^\s*```/.exec(after);
  if (fence && opening && (before.split("```").length - 1) % 2) return [[opening.index, end + fence[0].length]];
  if (fence && gap.includes("```")) return [[index, end + fence[0].length]];
  const tick = /`+[ \t]*$/.exec(before);
  const closing = /^[ \t]*`+/.exec(after);
  if (closing && (tick || gap.includes("`"))) return [[tick?.index ?? index, end + closing[0].length]];
  return [[index, end]];
}

function resultSpans(message: string): Span[] {
  const spans: Span[] = [...message.matchAll(FENCED_JSON)]
    .filter((match) => statusLength(match[1], false) !== null)
    .map((match) => [match.index, match.index + match[0].length]);
  const last = message.lastIndexOf(SENTINEL);
  let done = 0;
  for (let index = message.indexOf(SENTINEL); index !== -1; index = message.indexOf(SENTINEL, index + 1)) {
    const after = index + SENTINEL.length;
    const start = message.indexOf("{", after);
    const next = message.indexOf(SENTINEL, after);
    if (index < done || start === -1 || (next !== -1 && next < start)) continue;
    // Only the last prefix may introduce a truncated object, as in the parser.
    const length = payloadLength(message.slice(start).trimEnd(), index === last);
    // A later prefix inside the object is the one the parser would read.
    if (length === null || (index < last && last < start + length)) continue;
    done = start + length;
    spans.push(...payloadSpans(message, index, start, done));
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

export function buildLogEntries(events: RunEvent[]): LogEntry[] {
  const entries: LogEntry[] = [];
  const phases = new Map<string, LogEntry>();
  const checks = new Map<string, LogEntry>();
  // Facts already listed, so a later event does not list them again.
  const shown = new Set<string>();
  const errors: string[] = [];
  const has = (type: string) => events.some((event) => event.type === type);
  const failureReported = has("error");

  const add = (event: RunEvent, entry: Partial<LogEntry> & { title: string }): LogEntry => {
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
    entries.push(created);
    return created;
  };

  const detail = (entry: LogEntry, label: string | null, content: string) => {
    entry.details.push({ id: `${entry.id}-${entry.details.length}`, label, content });
  };

  const fields = (entry: LogEntry, data: Record<string, unknown>, prefix = "") => {
    for (const [key, value] of Object.entries(data)) {
      if (!prefix && HIDDEN_FIELDS.has(key)) continue;
      if (value === null || value === undefined || value === "" || typeof value === "boolean") continue;
      if (Array.isArray(value) && value.length === 0) continue;
      const nested = record(value);
      if (nested && !prefix) {
        fields(entry, nested, `${key} `);
        continue;
      }
      const content =
        Array.isArray(value) && value.every((item) => typeof item === "string")
          ? value.map((item) => `- ${item}`).join("\n")
          : text(value);
      const fact = `${key}=${content}`;
      if (shown.has(fact) || content === entry.title) continue;
      shown.add(fact);
      detail(entry, `${prefix}${key}`.replace(/_/g, " "), content);
    }
  };

  // Stops every indicator once the run pauses or ends.
  const settle = () => {
    for (const entry of [...phases.values(), ...checks.values()]) {
      if (entry.state === "running") entry.state = null;
    }
  };

  for (const event of events) {
    const { data, type } = event;
    const raw = event.message ?? "";
    const phase = typeof data.phase === "string" ? data.phase : "";
    // Tool calls and command output are not the agent's prose.
    const prose = type === "log" && !data.kind && data.stream !== "checks" && data.stream !== "stderr";
    const message = prose ? withoutResultPayload(raw) : raw;

    if (raw && !message) continue;

    if (type === "phase.started") {
      // A resumed pause starts its phase again; it is still the same visit.
      let entry = phases.get(phase);
      if (!entry) {
        for (const open of phases.values()) if (open.state === "running") open.state = null;
        entry = add(event, { kind: "phase", category: "phase", title: message });
        phases.set(phase, entry);
        fields(entry, data);
      }
      entry.state = "running";
    } else if (type === "phase.finished") {
      const entry = phases.get(phase) ?? add(event, { kind: "phase", category: "phase", title: message });
      phases.delete(phase);
      entry.title = message || entry.title;
      entry.error = data.passed === false;
      entry.state = entry.error ? "failed" : "passed";
      fields(entry, data);
    } else if (type === "log" && (data.kind === "thinking" || data.kind === "tool")) {
      let entry = entries[entries.length - 1];
      if (entry?.kind !== "activity") entry = add(event, { kind: "activity", title: "" });
      const thinking = data.kind === "thinking";
      entry.title = thinking ? "Thinking" : message;
      const input = record(data.input);
      detail(
        entry,
        thinking ? "Thinking" : message,
        thinking ? message : input ? JSON.stringify(input) : "",
      );
    } else if (type === "log" && data.stream === "checks" && data.state) {
      const name = String(data.check);
      let entry = checks.get(name);
      if (data.state === "running" || !entry) {
        entry = add(event, { kind: "check", title: message });
        checks.set(name, entry);
        if (typeof data.command === "string") detail(entry, "command", data.command);
      }
      entry.title = message;
      entry.state = data.state as LogEntryState;
      entry.error = data.state === "failed";
    } else if (
      type === "log" &&
      (data.kind === "output" || data.stream === "stderr" || (data.stream === "checks" && !data.command))
    ) {
      let entry = typeof data.check === "string" ? checks.get(data.check) : undefined;
      if (!entry) {
        entry = entries[entries.length - 1];
        if (entry?.kind !== "output") entry = add(event, { kind: "output", title: "Technical output" });
      }
      const last = entry.details[entry.details.length - 1];
      if (last?.label === "output") last.content += `\n${message}`;
      else detail(entry, "output", message);
    } else if (type === "error") {
      if (errors.some((seen) => seen.includes(message))) continue;
      errors.push(message);
      settle();
      add(event, { title: message });
    } else if (type === "run.status") {
      const status = String(data.status);
      if (["succeeded", "failed", "cancelled", "needs_input"].includes(status)) settle();
      if (status === "failed" || status === "cancelled") {
        phases.clear();
        checks.clear();
      }
      const title = STATUS_TITLES[status];
      const repeated =
        !title ||
        (data.cancel_requested === true && status !== "cancelled") ||
        (status === "failed" && failureReported) ||
        (status === "succeeded" && entries.some((entry) => entry.kind === "phase" && entry.title === "Done")) ||
        entries[entries.length - 1]?.title === title;
      if (!repeated) add(event, { category: "phase", title, error: status === "failed" });
    } else if (type === "run.created") {
      const entry = add(event, { title: "Run created" });
      if (message) detail(entry, "task", message);
    } else if (type === "run.issues") {
      if (!has("issue.created")) add(event, { title: message });
    } else if (type === "run.pr") {
      const merged = events.some((other) => other.data.phase === "merge" && other.data.closed === true);
      if (!(merged && data.pr_state === "closed")) add(event, { title: message });
    } else if (type === "issue.created") {
      const issue = record(data.issue);
      const entry = add(event, { title: message });
      if (typeof issue?.url === "string") detail(entry, "url", issue.url);
    } else if (type === "interrupt.created") {
      const interrupt = record(data.interrupt);
      // An escalation quotes the failing report, which the log already holds.
      if (interrupt?.kind === "escalation") {
        detail(add(event, { title: text(interrupt.title ?? "Decision required") }), "question", message);
      } else {
        add(event, { title: message });
      }
    } else if (type === "interrupt.answered") {
      add(event, { title: `Answer: ${message}` });
    } else if (type === "log") {
      fields(add(event, { title: message }), data);
    } else {
      add(event, { title: message || type });
    }
  }

  // Activity carries no state of its own; see `runningEntryIds`.
  return entries;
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
