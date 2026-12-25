export type RunStatus =
  | "queued"
  | "running"
  | "needs_input"
  | "succeeded"
  | "failed"
  | "cancelled";

export type RunWorkflow = "implement" | "plan";

// A role-tagged clarification: the payload names which agent asked
// (`agent`) and where its answer returns (`return_to`) — the same value,
// since every agent node is named for its role. The implement workflow
// rides this kind; the plan workflow's single-agent interview keeps
// `agent_question`. Decisions are their own kinds — `escalation`
// (Continue/Cancel) and `plan_confirm` (file or refine) — never one
// overloaded graph decision.
export type InterruptKind =
  | "agent_question"
  | "clarify"
  | "escalation"
  | "plan_confirm"
  | "pr_review";
export type InterruptStatus = "pending" | "answered" | "cancelled";

/** The payload of a role-tagged clarify interrupt. */
export interface ClarifyPayload {
  agent: string;
  return_to: string;
}

/** The plan workflow's interview question: everything rides the title/body. */
export type AgentQuestionPayload = Record<string, never>;

/** The payload of the implement workflow's escalation decision. */
export interface EscalationPayload {
  /** Which failure loop reached the bound, the orchestrator's ignored
   * conflict, a delegate's role-view violation, or a role's unusable
   * decision. */
  origin:
    | "checks"
    | "tests"
    | "reviewer"
    | "conflicts"
    | "delegates"
    | "conflict_ignored"
    | "view_violation"
    | "protocol_breach";
  choices: string[];
  destructive: string[];
  /** Present exactly when the decision accepts the human's optional note
   * for the orchestrator (delivered on Continue). */
  prompt?: boolean;
}

/** The payload of the plan workflow's file-or-refine decision. */
export interface PlanConfirmPayload {
  choices: string[];
  destructive: string[];
}

/** The payload of the human's pull-request review decision. */
export interface PrReviewPayload {
  pr_url: string | null;
  pr_number: number | null;
  choices: string[];
  destructive: string[];
}

export interface IssueLink {
  title: string;
  url: string;
  number: number | null;
  // The plan's grouping label — its goal title — shared by every issue of one plan.
  label: string | null;
}

// One open issue of the connected repository, as the dispatch picker shows
// it. Title-grade by design: the issue's content is pulled by the workflow
// when the selected issue's run starts, never sent along with the listing.
export interface IssueInfo {
  number: number;
  title: string;
  url: string;
  labels: string[];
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
  // Discriminated by `kind`: AgentQuestionPayload, ClarifyPayload,
  // EscalationPayload, PlanConfirmPayload, or PrReviewPayload. Components
  // read payload fields defensively, so a row written by an older backend
  // can never break the card.
  payload:
    | AgentQuestionPayload
    | ClarifyPayload
    | EscalationPayload
    | PlanConfirmPayload
    | PrReviewPayload;
  status: InterruptStatus;
  response: string | null;
  // The optional note the human attached to an escalation decision —
  // recorded beside the choice, delivered to the orchestrator on Continue.
  // Null on every other kind and on rows written by an older backend.
  prompt: string | null;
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
  // Bound on automatic failure/retry loops; a clarify never counts.
  attempts: number;
  ready: boolean;
  missing: string[];
  runtime_connected: boolean;
  repo_connected: boolean;
  // Every agent the factory runs, keyed by name.
  agents: string[];
  runtimes: RuntimeOption[];
  model_connectors: ConnectorOption[];
}

// The pipeline the cockpit renders for each workflow — its nodes, side
// pauses, and every transition with its condition — lives in `lib/pipeline`
// (`pipelineFor`). It mirrors the backend graphs node for node.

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
