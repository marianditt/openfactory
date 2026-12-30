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

export function failure<T>(text: string, overrides: Partial<T> = {}): T {
  return anEvent<T>("error", text, {}, overrides, "error");
}

export function status<T>(value: string, overrides: Partial<T> = {}): T {
  return anEvent<T>("run.status", null, { status: value }, overrides);
}
