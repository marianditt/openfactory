import type { Activity, Step } from "../../lib/types";
import { stubRun, type Call } from "../apiStub.test-helper";
import { FedStream } from "../fedStream.test-helper";
import { aRun, type TestRun } from "../runs.test-helper";
import { vi } from "vitest";

export function aStep(number: number, phase: string, overrides: Partial<Step> = {}): Step {
  return {
    number,
    phase,
    status: "done",
    outcome: null,
    asks: null,
    started_at: "2026-01-01T12:00:00Z",
    ended_at: "2026-01-01T12:01:05Z",
    received: [],
    attempts: [],
    files: [],
    ...overrides,
  };
}

export function anAttempt(outcome: Step["attempts"][number]["outcome"], model = "opus") {
  return {
    account: "claude-code",
    model,
    started_at: "2026-01-01T12:00:00Z",
    ended_at: outcome && "2026-01-01T12:01:00Z",
    outcome,
  };
}

export function did(kind: Activity["kind"], text = "", facts: Partial<Activity> = {}): Activity {
  return {
    time: "2026-01-01T12:00:30Z",
    kind,
    text,
    attempt: null,
    call: null,
    tool: null,
    input: null,
    failed: false,
    ...facts,
  };
}

/** What the backend holds of one run; a test may change it while the page is open. */
export interface Recorded {
  steps: Step[];
  activity: Record<number, Activity[]>;
  files: Record<string, string>;
}

/** The API of a run with these steps, over a stream the test feeds by hand. */
export function stubSteps(recorded: Recorded, run: Partial<TestRun> = {}): Call[] {
  FedStream.opened = [];
  const calls = stubRun(aRun(run), (path) => {
    const rest = path.replace("/api/runs/run_1/", "");
    if (rest === "steps") return recorded.steps;
    const activity = /^steps\/(\d+)\/activity\?after=(\d+)$/.exec(rest);
    if (activity) return (recorded.activity[Number(activity[1])] ?? []).slice(Number(activity[2]));
    if (!rest.startsWith("files/")) return undefined;
    const text = recorded.files[rest.slice("files/".length)];
    return new Response(text ?? "", { status: text === undefined ? 404 : 200 });
  });
  vi.stubGlobal("EventSource", FedStream);
  return calls;
}
