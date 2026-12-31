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
  /** Which failure loop reached the bound, checks that Docker cannot run, or an agent that broke a
   * rule twice. */
  origin:
    | "checks"
    | "tests"
    | "quality"
    | "unavailable"
    | "implementation_reviewer"
    | "plan_reviewer"
    | "conflicts"
    | "delegates"
    | "violation";
  choices: string[];
  destructive: string[];
}

/** The payload of the plan workflow's file-or-refine decision. */
export interface PlanConfirmPayload {
  goal: string;
  repo: string | null;
  /** Each proposed issue with its full markdown body, as it would be filed. */
  issues: { title: string; body: string }[];
  /** Whom an @ in the remark can name; missing in older rows. */
  agents?: string[];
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
  // The remark the human added beside a decision's choice; null without one.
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

/** A command and how it ended; without an exit code it was stopped or never ran. */
export interface Command {
  name: string;
  command: string;
  exit_code: number | null;
  seconds: number | null;
  // Files beside the message: the complete output, and every test's result.
  output_file: string | null;
  results_file: string | null;
  tests: TestCounts | null;
}

/** How a step's work ended: a gate that found problems ran through all the same. */
export type StepOutcome = "ok" | "failed" | "unavailable" | "skipped";

/** One try of an agent at its step, on one model. */
export interface StepAttempt {
  account: string;
  model: string;
  started_at: string;
  ended_at: string | null;
  outcome: "ok" | "invalid_result" | "limit" | "signed_out" | "crashed" | "interrupted" | null;
}

/** One visit of the run to a phase, numbered across the run. */
export interface Step {
  number: number;
  phase: string;
  status: "running" | "waiting" | "done" | "failed" | "cancelled";
  outcome: StepOutcome | null;
  /** What a waiting step asks about, such as `account` when no AI account can go on. */
  asks: string | null;
  started_at: string;
  ended_at: string | null;
  /** Files of earlier steps it was given, such as `0003-orchestrator/out/task.json`. */
  received: string[];
  attempts: StepAttempt[];
  /** Files it wrote itself. */
  files: string[];
}

/** One entry of what happened while a step ran; a field without a value is null, "" or false. */
export interface Activity {
  time: string;
  kind:
    | "thought"
    | "message"
    | "tool_call"
    | "tool_result"
    | "usage"
    | "action"
    | "output"
    | "asked"
    | "answered"
    | "error";
  text: string;
  attempt: number | null;
  call: string | null;
  tool: string | null;
  input: Record<string, unknown> | null;
  failed: boolean;
}

/** The parts of a `result` message that have a display of their own. */
export interface StepResult {
  status: StepOutcome;
  commands: Command[];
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
  "log",
  "interrupt.created",
  "interrupt.answered",
  "artifact.updated",
  "run.pr",
  "run.issues",
  "issue.created",
  "run.resumed_verification",
  "run.yielded",
  "run.continued",
  "error",
] as const;
