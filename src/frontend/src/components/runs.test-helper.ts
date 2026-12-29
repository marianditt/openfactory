/** Every field of a run as the API returns it. */
export type TestRun = {
  id: string;
  status: "queued" | "running" | "needs_input" | "failed" | "succeeded" | "cancelled";
  task: string;
  workflow: "implement" | "plan";
  repo: string | null;
  issue: string | null;
  issue_links: never[];
  branch: string | null;
  commit_sha: string | null;
  base_sha: string | null;
  plan: string | null;
  summary: string | null;
  error: string | null;
  pr_url: string | null;
  pr_number: number | null;
  pr_state: string | null;
  merged_sha: string | null;
  awaiting_interrupt_id: string | null;
  excepted_findings?: number | undefined;
  cancel_requested: boolean;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
};

export function aRun(overrides: Partial<TestRun> = {}): TestRun {
  const at = "2026-01-01T12:00:00Z";
  return {
    id: "run_1",
    status: "running",
    task: "Add a health check",
    workflow: "implement",
    repo: "owner/repo",
    issue: null,
    issue_links: [],
    branch: null,
    commit_sha: null,
    base_sha: null,
    plan: null,
    summary: null,
    error: null,
    pr_url: null,
    pr_number: null,
    pr_state: null,
    merged_sha: null,
    awaiting_interrupt_id: null,
    excepted_findings: 0,
    cancel_requested: false,
    created_at: at,
    updated_at: at,
    started_at: at,
    finished_at: null,
    ...overrides,
  };
}

let sequence = 0;

/** One run event, numbered in the order it was built. */
export function anEvent<T>(
  type: string,
  message: string | null = null,
  data: object = {},
  overrides: Partial<T> = {},
  level = "info",
): T {
  sequence += 1;
  return {
    id: sequence,
    seq: sequence,
    run_id: "run_1",
    type,
    level,
    message,
    data,
    created_at: new Date(Date.UTC(2026, 0, 1, 12, 0, sequence)).toISOString(),
    ...overrides,
  } as T;
}
