import { useCallback, useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "../lib/api";
import type { Activity, Step } from "../lib/types";

export function isOpenStep(step: Step): boolean {
  return step.status === "running" || step.status === "waiting";
}

/** The run's steps in order; `useRunEvents` refreshes them when one changes. */
export function useSteps(runId: string) {
  return useQuery({ queryKey: ["steps", runId], queryFn: () => api.steps(runId) });
}

/** The text of a file that a step wrote. A finished step's files never change. */
export function useStepFile(runId: string, file: string, version: string) {
  return useQuery({
    queryKey: ["step-file", runId, file, version],
    queryFn: () => api.stepFile(runId, file),
  });
}

/**
 * What happened in one step. Each request asks for what follows the entries
 * already here, one at a time, so nothing is lost or shown twice, whatever the
 * connection did meanwhile. Use it in a component keyed by the step.
 */
export function useActivity(runId: string, step: Step, signal: number) {
  const [entries, setEntries] = useState<Activity[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useState<Error | null>(null);
  const reading = useRef({ have: 0, busy: false, again: false });

  const read = useCallback(async () => {
    const state = reading.current;
    state.again = true;
    if (state.busy) return;
    state.busy = true;
    try {
      while (state.again) {
        state.again = false;
        const more = await api.activity(runId, step.number, state.have);
        state.have += more.length;
        if (more.length > 0) setEntries((previous) => [...previous, ...more]);
      }
      setError(null);
    } catch (reason) {
      setError(reason as Error);
    } finally {
      state.busy = false;
      setLoaded(true);
    }
  }, [runId, step.number]);

  // A finished step is read once more when it ends, and then never again.
  const news = isOpenStep(step) ? signal : step.status;
  useEffect(() => {
    void read();
  }, [read, news]);

  return { entries, loaded, error };
}
