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
  | "pr_review"
  | "blocked";
export type InterruptStatus = "pending" | "answered" | "cancelled";

/** The payload of a role-tagged clarify interrupt. */
export interface ClarifyPayload {
  agent: string;
  return_to: string;
}

/** The plan workflow's interview question: everything rides the title/body. */
export type AgentQuestionPayload = Record<string, never>;

export interface FindingRef {
  rule: string;
  file: string;
  fingerprint: string;
  line?: number;
}

export interface QualityGrant {
  findings: FindingRef[];
  reason: string;
  expires_on: string | null;
}

export type QualityExceptionInput = {
  reason: string;
  expires_on: string | null;
} & (
  | { scope: "rule"; rule: string; path: string }
  | { scope: "path"; path: string }
);

export interface QualityException {
  id: string;
  scope: "finding" | "rule" | "path";
  reason: string;
  created_at: string;
  expires_on: string | null;
  rule: string | null;
  file: string | null;
  path: string | null;
}

/** The payload of the implement workflow's escalation decision. */
export interface EscalationPayload {
  /** Which failure loop reached the bound, checks that Docker cannot run, the orchestrator's ignored
   * conflict, a delegate's role-view violation, or a role's unusable
   * decision. */
  origin:
    | "checks"
    | "tests"
    | "quality"
    | "unavailable"
    | "implementation_reviewer"
    | "plan_reviewer"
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
  goal: string;
  repo: string | null;
  /** Each proposed issue with its full markdown body, as it would be filed. */
  issues: { title: string; body: string }[];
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

/** The payload of a run that waits until an AI account can be used again. */
export interface BlockedPayload {
  agent: string;
  /** When the first limit resets; null when only the user can fix it. */
  retry_at: string | null;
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
  // Findings the human's exceptions covered in the latest quality round.
  excepted_findings?: number;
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
  // EscalationPayload, PlanConfirmPayload, PrReviewPayload, or BlockedPayload. Components
  // read payload fields defensively, so a row written by an older backend
  // can never break the card.
  payload:
    | AgentQuestionPayload
    | ClarifyPayload
    | EscalationPayload
    | PlanConfirmPayload
    | PrReviewPayload
    | BlockedPayload;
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

/** How many tests ran, and how they ended. */
export interface TestCounts {
  total: number;
  failed: number;
  skipped: number;
}

/** How one step of a gate round ended, and the files with what it said. */
export interface GateStep {
  name: string;
  command: string;
  passed: boolean;
  exit_code: number | null;
  seconds: number | null;
  findings: number;
  output: string;
  lines: number;
  // Known when the tests wrote their results; `results` is their file.
  tests: TestCounts | null;
  results: string;
}

/** One round of the checks, quality, or tests gate. */
export interface GateRound {
  id: string;
  gate: "checks" | "quality" | "tests";
  passed: boolean;
  unavailable: boolean;
  finished_at: string;
  steps: GateStep[];
}

/** One model of one AI account. */
export interface ModelChoice {
  account: string;
  model: string;
}

export interface AgentInfo {
  name: string;
  description: string;
  skill: string;
  // In the order they are tried.
  models: ModelChoice[];
}

export type Quality = "economical" | "balanced" | "best";

export interface UsageWindow {
  name: string;
  // From 0 to 1.
  used: number;
  resets_at: string | null;
}

export interface Account {
  name: string;
  label: string;
  description: string;
  // The ways to sign in, to choose from when there is more than one.
  login_methods: string[];
  connected: boolean;
  usage: UsageWindow[];
  // Models that reached their limit, and when they work again.
  limited: { model: string; until: string }[];
}

export interface AccountModel {
  id: string;
  // A warning to show beside the model, or empty.
  note: string;
}

/** What a sign-in window reports beside the program's own output. */
export interface SignInState {
  state: "preparing" | "ready" | "checking" | "connected" | "failed";
  message?: string;
}

export interface FactoryReadiness {
  ready: boolean;
  missing: ("ai_account" | "repository")[];
  account_connected: boolean;
  repo_connected: boolean;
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

export interface PublicConfig extends FactoryReadiness {
  // The factory's release version (baked into the backend image).
  version: string;
  repo_connector: string;
  repo_default: string | null;
  github_configured: boolean;
  pr_review: boolean;
  // Bound on automatic failure/retry loops; a clarify never counts.
  attempts: number;
  // Every agent the factory runs, keyed by name.
  agents: string[];
  // Null once the user chose the models of an agent.
  quality: Quality | null;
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
  "issue.label_warning",
  "run.resumed_verification",
  "run.yielded",
  "run.continued",
  "error",
] as const;
