import { anEvent } from "./runs.test-helper";

export function started<T>(
  phase: string,
  message = `Start ${phase}`,
  overrides: Partial<T> = {},
): T {
  return anEvent<T>("phase.started", message, { phase }, overrides);
}

export function finished<T>(
  phase: string,
  message = `Finish ${phase}`,
  data: object = {},
  overrides: Partial<T> = {},
): T {
  return anEvent<T>("phase.finished", message, { ...data, phase }, overrides);
}

export function step<T>(check: string, state: string, overrides: Partial<T> = {}): T {
  const data = { stream: "checks", kind: "progress", check, state };
  return anEvent<T>("log", `${check} ${state}`, data, overrides);
}

export function tool<T>(file: string, overrides: Partial<T> = {}): T {
  const data = { stream: "agent", kind: "tool", tool: "Read", input: { file_path: file } };
  return anEvent<T>("log", `Read: ${file}`, data, overrides);
}

export function output<T>(line: string, overrides: Partial<T> = {}): T {
  return anEvent<T>("log", line, { kind: "output" }, overrides);
}

/** The agent's prose: a log event of no particular kind. */
export function said<T>(text: string, overrides: Partial<T> = {}): T {
  return anEvent<T>("log", text, { stream: "agent" }, overrides);
}

export function failure<T>(text: string, overrides: Partial<T> = {}): T {
  return anEvent<T>("error", text, {}, overrides, "error");
}

export function status<T>(value: string, overrides: Partial<T> = {}): T {
  return anEvent<T>("run.status", null, { status: value }, overrides);
}

/** The log entry the jump controls last moved to. */
export function current(): Element {
  const entry = document.querySelector("[data-entry-id][aria-current]");
  if (!entry) throw new Error("no log entry is marked current");
  return entry;
}

/**
 * A log entry's sign that it is still in progress, on the entry or within it.
 * Anything outside the entries, such as the empty log's cursor, does not count.
 */
export function running(): Element | null {
  const marks = ['[aria-busy="true"]', ".animate-pulse", ".animate-spin"];
  const selectors = marks.flatMap((mark) => [`[data-entry-id]${mark}`, `[data-entry-id] ${mark}`]);
  return document.querySelector(selectors.join(", "));
}
