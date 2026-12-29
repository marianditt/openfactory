import { finished, started } from "./logEvents.test-helper";
import { anEvent } from "./runs.test-helper";

type Interruption = { id: string; kind: string; payload: Record<string, unknown> };

export function interrupted<T>(
  message: string,
  interrupt: Interruption,
  overrides: Partial<T> = {},
): T {
  return anEvent<T>("interrupt.created", message, { interrupt }, overrides);
}

export function asked<T>(
  question: string,
  id: string,
  agent: string,
  overrides: Partial<T> = {},
): T {
  const payload = { agent, return_to: agent };
  return interrupted<T>(question, { id, kind: "clarify", payload }, overrides);
}

export function escalated<T>(
  message: string,
  id: string,
  origin: string,
  choice?: string,
  overrides: Partial<T> = {},
): T {
  const payload = { origin, choices: ["Continue", choice ?? "Cancel"] };
  return interrupted<T>(message, { id, kind: "escalation", payload }, overrides);
}

function visit<T>(
  phase: string,
  begin: string,
  end: string,
  data: object = {},
  overrides: Partial<T> = {},
): T[] {
  return [started<T>(phase, begin, overrides), finished<T>(phase, end, data, overrides)];
}

function routed<T>(to: string, overrides: Partial<T>): T[] {
  return visit<T>("orchestrator", "Routing the round", `Routed to ${to}`, {}, overrides);
}

export function walkToCode<T>(overrides: Partial<T> = {}): T[] {
  return [
    ...visit<T>("prepare", "Preparing workspace", "Workspace ready", {}, overrides),
    ...routed<T>("tester", overrides),
    ...visit<T>("tester", "Writing the tests", "Tests ready", {}, overrides),
    ...routed<T>("implementer", overrides),
    started<T>("implementer", "Implementing", overrides),
  ];
}

export function routedToCommit<T>(overrides: Partial<T> = {}): T[] {
  return [
    finished<T>("implementer", "Implementation ready", {}, overrides),
    ...routed<T>("commit", overrides),
    started<T>("commit", "Committing", overrides),
  ];
}

export function walkToRebase<T>(overrides: Partial<T> = {}): T[] {
  return [
    ...walkToCode<T>(overrides),
    ...routedToCommit<T>(overrides),
    finished<T>("commit", "Committed", {}, overrides),
    started<T>("rebase", "Rebasing", overrides),
  ];
}

function walkToChecks<T>(passed: boolean, overrides: Partial<T>): T[] {
  return [
    ...walkToRebase<T>(overrides),
    finished<T>("rebase", "Rebased", {}, overrides),
    ...visit<T>("checks", "Running checks", "Checks finished", { passed }, overrides),
  ];
}

export function walkToFailedChecks<T>(overrides: Partial<T> = {}): T[] {
  return walkToChecks<T>(false, overrides);
}

export function walkToReview<T>(overrides: Partial<T> = {}): T[] {
  const passed = { passed: true };
  return [
    ...walkToChecks<T>(true, overrides),
    ...visit<T>("quality", "Judging quality", "Quality passed", passed, overrides),
    ...visit<T>("tests", "Running tests", "Tests passed", passed, overrides),
    started<T>("implementation_reviewer", "Agent review", overrides),
  ];
}

export function walkToRejection<T>(overrides: Partial<T> = {}): T[] {
  const verdict = "Rejected — routing the round";
  return [
    ...walkToReview<T>(overrides),
    finished<T>("implementation_reviewer", verdict, { approved: false }, overrides),
  ];
}
