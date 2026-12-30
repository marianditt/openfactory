import type {
  Account,
  AccountModel,
  AgentInfo,
  DiffResponse,
  FactoryReadiness,
  GateRound,
  Interrupt,
  IssueInfo,
  ModelChoice,
  PublicConfig,
  Quality,
  QualityException,
  QualityExceptionInput,
  QualityGrant,
  RepoChecksConfig,
  Run,
  RunEvent,
  RunWorkflow,
  SystemUpgrade,
  SystemVersion,
} from "./types";

const BASE = "/api";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = (await response.json()) as { detail?: string };
      detail = body.detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new Error(detail || `request failed (${response.status})`);
  }
  // Deletions answer without a body.
  return (response.status === 204 ? undefined : await response.json()) as T;
}

export const api = {
  health: () =>
    request<{ status: string; version: string }>("/health"),
  config: () => request<PublicConfig>("/config"),
  accounts: () => request<Account[]>("/accounts"),
  accountModels: (name: string) => request<AccountModel[]>(`/accounts/${name}/models`),
  disconnectAccount: (name: string) => request<undefined>(`/accounts/${name}`, { method: "DELETE" }),
  connectRepository: (input: {
    connector: string;
    repo: string;
    branch: string | null;
    token: string | null;
  }) =>
    request<FactoryReadiness>("/setup/repository", {
      method: "PUT",
      body: JSON.stringify(input),
    }),
  disconnectRepository: () =>
    request<FactoryReadiness>("/setup/repository", { method: "DELETE" }),
  agents: () => request<AgentInfo[]>("/agents"),
  setAgentModels: (name: string, models: ModelChoice[]) =>
    request<AgentInfo>(`/agents/${name}/models`, {
      method: "PUT",
      body: JSON.stringify({ models }),
    }),
  setQuality: (quality: Quality) =>
    request<AgentInfo[]>("/quality", { method: "PUT", body: JSON.stringify({ quality }) }),
  repoChecks: (repo?: string | null) =>
    request<RepoChecksConfig>(`/repo-checks${repo ? `?repo=${encodeURIComponent(repo)}` : ""}`),
  saveRepoChecks: (config: RepoChecksConfig, repo?: string | null) =>
    request<RepoChecksConfig>(`/repo-checks${repo ? `?repo=${encodeURIComponent(repo)}` : ""}`, {
      method: "PUT",
      body: JSON.stringify(config),
    }),
  discoverRepoChecks: (repo?: string | null) =>
    request<RepoChecksConfig>(`/repo-checks/discover${repo ? `?repo=${encodeURIComponent(repo)}` : ""}`, {
      method: "POST",
    }),
  runs: () => request<Run[]>("/runs"),
  run: (id: string) => request<Run>(`/runs/${id}`),
  // The issue entry point's picker list: the connected repository's open
  // issues, titles only — the content is pulled by the backend when the
  // selected issue runs.
  issues: () => request<IssueInfo[]>("/issues"),
  createRun: (
    task: string,
    repo: string | null,
    issue: string | null,
    workflow: RunWorkflow = "implement",
  ) =>
    request<Run>("/runs", {
      method: "POST",
      body: JSON.stringify({
        task,
        repo: repo || null,
        issue: issue || null,
        workflow,
      }),
    }),
  events: (id: string) => request<RunEvent[]>(`/runs/${id}/events.json`),
  interrupts: (id: string) => request<Interrupt[]>(`/runs/${id}/interrupts`),
  inbox: () => request<Interrupt[]>("/interrupts?status=pending"),
  respond: (
    runId: string,
    interruptId: string,
    response: string,
    prompt?: string,
    exceptions?: QualityGrant,
  ) =>
    request<Interrupt>(`/runs/${runId}/interrupts/${interruptId}/respond`, {
      method: "POST",
      body: JSON.stringify({ response, ...(prompt ? { prompt } : {}), exceptions }),
    }),
  qualityExceptions: (repo: string) =>
    request<QualityException[]>(`/quality-exceptions?repo=${encodeURIComponent(repo)}`),
  addQualityException: (repo: string, input: QualityExceptionInput) =>
    request<QualityException>(`/quality-exceptions?repo=${encodeURIComponent(repo)}`, {
      method: "POST",
      body: JSON.stringify(input),
    }),
  revokeQualityException: (repo: string, id: string) =>
    request<undefined>(`/quality-exceptions/${id}?repo=${encodeURIComponent(repo)}`, {
      method: "DELETE",
    }),
  cancel: (id: string) => request<Run>(`/runs/${id}/cancel`, { method: "POST" }),
  retry: (id: string) => request<Run>(`/runs/${id}/retry`, { method: "POST" }),
  canResumeVerification: (id: string) =>
    request<{ eligible: boolean }>(`/runs/${id}/resume-verification`),
  resumeVerification: (id: string) =>
    request<Run>(`/runs/${id}/resume-verification`, { method: "POST" }),
  diff: (id: string) => request<DiffResponse>(`/runs/${id}/diff`),
  reports: (id: string) => request<GateRound[]>(`/runs/${id}/reports`),
  syncPullRequest: (id: string) =>
    request<Run>(`/runs/${id}/pull-request/sync`, { method: "POST" }),
  closePullRequest: (id: string) =>
    request<Run>(`/runs/${id}/pull-request/close`, { method: "POST" }),
  systemVersion: () => request<SystemVersion>("/system/version"),
  upgradeStack: () =>
    request<SystemUpgrade>("/system/upgrade", {
      method: "POST",
      body: JSON.stringify({ force: false }),
    }),
};

export function reportUrl(id: string, round: string, output: string): string {
  return `${BASE}/runs/${id}/reports/${round}/${encodeURIComponent(output)}`;
}

export function runEventUrl(id: string, after = 0): string {
  return `${BASE}/runs/${id}/events?after=${after}`;
}

export function signInUrl(account: string, method: string): string {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  return `${scheme}://${location.host}${BASE}/accounts/${account}/login?${new URLSearchParams({ method })}`;
}
