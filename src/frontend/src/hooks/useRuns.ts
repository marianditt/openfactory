import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryKey,
} from "@tanstack/react-query";
import { api } from "../lib/api";
import type {
  ModelChoice,
  Quality,
  QualityExceptionInput,
  QualityGrant,
  RepoChecksConfig,
  Run,
  RunWorkflow,
} from "../lib/types";

const ACTIVE = new Set<Run["status"]>(["queued", "running", "needs_input"]);

function invalidate(queryClient: QueryClient, stale: QueryKey[]) {
  for (const queryKey of stale) {
    void queryClient.invalidateQueries({ queryKey });
  }
}

/** A mutation that refreshes the `stale` queries once it succeeds. */
function useRefreshingMutation<TData, TInput = void>(
  stale: QueryKey[],
  mutationFn: (input: TInput) => Promise<TData>,
) {
  const queryClient = useQueryClient();
  return useMutation({ mutationFn, onSuccess: () => invalidate(queryClient, stale) });
}

/** A mutation whose resulting run replaces the cached one, then refreshes `stale`. */
function useRunChange(mutationFn: () => Promise<Run>, stale: QueryKey[]) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: (run) => {
      void queryClient.setQueryData(["run", run.id], run);
      invalidate(queryClient, stale);
    },
  });
}

/** Everything an answered or closed decision changes. */
function decisionKeys(runId: string | null): QueryKey[] {
  return [["run", runId], ["runs"], ["interrupts", runId], ["inbox"]];
}

export function useConfig() {
  return useQuery({ queryKey: ["config"], queryFn: api.config, staleTime: 60_000 });
}

/** Refresh everything that depends on what is connected. */
export function useRefreshSetup() {
  const queryClient = useQueryClient();
  return () => {
    for (const key of ["config", "accounts", "account-models", "agents", "repo-checks", "issues"]) {
      void queryClient.invalidateQueries({ queryKey: [key] });
    }
  };
}

function useSetupMutation<TInput>(mutationFn: (input: TInput) => Promise<unknown>) {
  // Also after a failure: a refused step may have changed something before it.
  return useMutation({ mutationFn, onSettled: useRefreshSetup() });
}

export function useAccounts() {
  return useQuery({ queryKey: ["accounts"], queryFn: api.accounts, refetchInterval: 30_000 });
}

export function useAccountModels(name: string | undefined) {
  return useQuery({
    queryKey: ["account-models", name],
    queryFn: () => api.accountModels(name!),
    enabled: Boolean(name),
    // The account itself has to be asked, which takes a few seconds.
    staleTime: 10 * 60_000,
  });
}

export function useDisconnectAccount() {
  return useSetupMutation((name: string) => api.disconnectAccount(name));
}

export function useSetQuality() {
  return useSetupMutation((quality: Quality) => api.setQuality(quality));
}

export function useSetAgentModels() {
  return useSetupMutation((input: { name: string; models: ModelChoice[] }) =>
    api.setAgentModels(input.name, input.models),
  );
}

export function useConnectRepository() {
  return useSetupMutation(
    (input: { connector: string; repo: string; branch: string | null; token: string | null }) =>
      api.connectRepository(input),
  );
}

export function useDisconnectRepository() {
  return useSetupMutation(() => api.disconnectRepository());
}

export function useRuns() {
  return useQuery({
    queryKey: ["runs"],
    queryFn: api.runs,
    refetchInterval: 4_000,
  });
}

export function useIssues(open: boolean) {
  return useQuery({
    queryKey: ["issues"],
    queryFn: api.issues,
    enabled: open,
    staleTime: 15_000,
  });
}

export function useRun(runId: string | null) {
  return useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.run(runId!),
    enabled: Boolean(runId),
    refetchInterval: (query) => {
      const run = query.state.data;
      return run && ACTIVE.has(run.status) ? 2_000 : false;
    },
  });
}

export function useRunInterrupts(runId: string | null) {
  return useQuery({
    queryKey: ["interrupts", runId],
    queryFn: () => api.interrupts(runId!),
    enabled: Boolean(runId),
    refetchInterval: 5_000,
  });
}

export function useInbox() {
  return useQuery({
    queryKey: ["inbox"],
    queryFn: api.inbox,
    refetchInterval: 5_000,
  });
}

export function useDiff(runId: string | null) {
  return useQuery({
    queryKey: ["diff", runId],
    queryFn: () => api.diff(runId!),
    enabled: Boolean(runId),
  });
}

/** The run's gate rounds; `finished` is how many the page has seen end. */
export function useReports(runId: string, finished: number) {
  return useQuery({
    queryKey: ["reports", runId, finished],
    queryFn: () => api.reports(runId),
    placeholderData: keepPreviousData,
  });
}

export function useCreateRun() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: {
      task: string;
      repo: string | null;
      issue: string | null;
      workflow?: RunWorkflow;
    }) => api.createRun(input.task, input.repo, input.issue, input.workflow),
    onSuccess: (run) => {
      void queryClient.invalidateQueries({ queryKey: ["runs"] });
      void queryClient.setQueryData(["run", run.id], run);
    },
  });
}

export function useRespond(runId: string | null) {
  // The note is passed only when there is one, so a plain choice stays a
  // three-argument call — the escalation's optional guidance is additive.
  return useRefreshingMutation(
    decisionKeys(runId),
    (input: {
      interruptId: string;
      response: string;
      prompt?: string;
      exceptions?: QualityGrant;
    }) => {
      const { interruptId, response, prompt, exceptions } = input;
      if (exceptions) return api.respond(runId!, interruptId, response, undefined, exceptions);
      return prompt
        ? api.respond(runId!, interruptId, response, prompt)
        : api.respond(runId!, interruptId, response);
    },
  );
}

export function useAgents() {
  return useQuery({ queryKey: ["agents"], queryFn: api.agents, staleTime: 30_000 });
}

export function useRepoChecks(repo?: string | null) {
  return useQuery({
    queryKey: ["repo-checks", repo ?? ""],
    queryFn: () => api.repoChecks(repo ?? undefined),
    staleTime: 10_000,
  });
}

export function useSaveRepoChecks(repo?: string | null) {
  return useRefreshingMutation([["repo-checks", repo ?? ""]], (config: RepoChecksConfig) =>
    api.saveRepoChecks(config, repo ?? undefined),
  );
}

export function useDiscoverRepoChecks(repo?: string | null) {
  return useRefreshingMutation([["repo-checks", repo ?? ""]], () =>
    api.discoverRepoChecks(repo ?? undefined),
  );
}

export function useQualityExceptions(repo: string) {
  return useQuery({
    queryKey: ["quality-exceptions", repo],
    queryFn: () => api.qualityExceptions(repo),
  });
}

export function useAddQualityException(repo: string) {
  return useRefreshingMutation([["quality-exceptions", repo]], (input: QualityExceptionInput) =>
    api.addQualityException(repo, input),
  );
}

export function useRevokeQualityException(repo: string) {
  return useRefreshingMutation([["quality-exceptions", repo]], (id: string) =>
    api.revokeQualityException(repo, id),
  );
}

export function useCancel(runId: string | null) {
  return useRunChange(() => api.cancel(runId!), [["run", runId], ["runs"]]);
}

export function useRetry(runId: string | null) {
  return useRefreshingMutation([["runs"]], () => api.retry(runId!));
}

export function useResumeVerification(runId: string | null) {
  return useRunChange(() => api.resumeVerification(runId!), [["run", runId], ["runs"]]);
}

export function useCanResumeVerification(runId: string | null, enabled: boolean) {
  return useQuery({
    queryKey: ["resume-verification", runId],
    queryFn: () => api.canResumeVerification(runId!),
    enabled: Boolean(runId) && enabled,
    staleTime: 5_000,
  });
}

export function useSyncPullRequest(runId: string | null) {
  return useRunChange(() => api.syncPullRequest(runId!), [["runs"]]);
}

export function useRejectPullRequest(runId: string | null) {
  return useRunChange(() => api.closePullRequest(runId!), decisionKeys(runId));
}
