export type RunStatus =
  | "queued"
  | "running"
  | "needs_input"
  | "succeeded"
  | "failed"
  | "cancelled";

export type RunWorkflow = "implement" | "plan";

export type InterruptKind = "agent_question" | "graph_decision" | "pr_review";
export type InterruptStatus = "pending" | "answered" | "cancelled";

export interface IssueLink {
  title: string;
  url: string;
  number: number | null;
  cluster: string | null;
}

export interface Run {
  id: string;
  status: RunStatus;
  task: string;
  workflow: RunWorkflow;
  repo: string | null;
  issue: string | null;
  // Issues the plan workflow filed on the work tracker, in filing order.
  issue_links: IssueLink[];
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
  cancel_requested: boolean;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface RunEvent {
  id: number;
  run_id: string;
  seq: number;
  type: string;
  level: "info" | "warn" | "error";
  message: string | null;
  data: Record<string, unknown>;
  created_at: string;
}

export interface Interrupt {
  id: string;
  run_id: string;
  kind: InterruptKind;
  title: string;
  body: string | null;
  payload: Record<string, unknown>;
  status: InterruptStatus;
  response: string | null;
  created_at: string;
  answered_at: string | null;
}

export interface DiffResponse {
  diff: string;
  files: string[];
}

export interface AgentModelInfo {
  current: string;
  default: string;
  available: string[];
}

export interface AgentInfo {
  name: string;
  skill: string;
  model: AgentModelInfo;
}

export interface RuntimeOption {
  name: string;
  label: string;
  description: string;
  available: boolean;
  connected: boolean;
}

export interface FactoryReadiness {
  ready: boolean;
  missing: Array<"agent_runtime" | "repository" | string>;
  agent_runtime: string;
  runtime_connected: boolean;
  repo_connected: boolean;
}

export interface ConnectorOption {
  name: string;
  description: string;
}

export interface SystemVersion {
  current: string;
  latest: string | null;
  update_available: boolean;
  release_url: string | null;
}

export interface SystemUpgrade {
  status: string;
  target: string | null;
}

export interface RepoCheck {
  name: string;
  command: string;
  stage: "precommit" | "prepush";
  source: "manual" | "discovered";
}

export interface RepoChecksConfig {
  checks: RepoCheck[];
  setup_command: string;
}

export interface PublicConfig {
  agent: string;
  agent_runtime: string;
  // The factory's release version (baked into the backend image).
  version: string;
  model: string;
  sandbox_enabled: boolean;
  model_connector: string;
  model_requires_key: boolean;
  repo_connector: string;
  repo_default: string | null;
  github_configured: boolean;
  pr_review: boolean;
  virtual_keys: boolean;
  static_check_command: string;
  checks_auto: boolean;
  escalation_threshold: number;
  checks_attempts: number;
  ready: boolean;
  missing: string[];
  runtime_connected: boolean;
  repo_connected: boolean;
  runtimes: RuntimeOption[];
  model_connectors: ConnectorOption[];
}

// The coding pipeline (the `implement` workflow). `rebase` runs once after
// commit, before both gates; a failing gate escalates under that gate's phase.
export const PHASES = [
  { id: "prepare", label: "Prepare" },
  { id: "clarify", label: "Clarify" },
  { id: "code", label: "Code" },
  { id: "commit", label: "Commit" },
  { id: "rebase", label: "Rebase" },
  { id: "checks", label: "Checks" },
  { id: "tests", label: "Tests" },
  { id: "publish", label: "Publish" },
  { id: "review", label: "Review" },
  { id: "merge", label: "Merge" },
  { id: "done", label: "Done" },
] as const;

// The interview-and-file-issues pipeline (the `plan` workflow).
export const PLAN_PHASES = [
  { id: "prepare", label: "Prepare" },
  { id: "interview", label: "Interview" },
  { id: "clarify", label: "Clarify" },
  { id: "confirm", label: "Confirm" },
  { id: "file", label: "File" },
  { id: "done", label: "Done" },
] as const;

export interface PhaseSpec {
  id: string;
  label: string;
}

export function phasesFor(workflow: RunWorkflow | undefined): readonly PhaseSpec[] {
  return workflow === "plan" ? PLAN_PHASES : PHASES;
}

export const EVENT_TYPES = [
  "run.created",
  "run.status",
  "phase.started",
  "phase.finished",
  "log",
  "interrupt.created",
  "interrupt.answered",
  "artifact.updated",
  "run.pr",
  "run.issues",
  "issue.created",
  "error",
] as const;
