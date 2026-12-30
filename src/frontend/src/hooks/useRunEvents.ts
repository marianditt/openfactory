import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { runEventUrl } from "../lib/api";
import { EVENT_TYPES, type RunEvent } from "../lib/types";

export type ConnectionState = "idle" | "live" | "reconnecting";

const INVALIDATING = new Set([
  "run.created",
  "run.status",
  "interrupt.created",
  "interrupt.answered",
  "artifact.updated",
  "run.pr",
  "run.issues",
  "issue.created",
]);

// When the browser gives up on an EventSource (a backend restart, a long
// network drop), it stays dead forever. Recreate it from the last seen event
// id — the server replays the gap, so the stream never silently stops and
// the pipeline keeps updating in real time.
const RESUME_DELAY = 2_000;

export function useRunEvents(runId: string | null) {
  const queryClient = useQueryClient();
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [connection, setConnection] = useState<ConnectionState>("idle");
  // Changes whenever a step may have new activity, also after a reconnect.
  const [activitySignal, setActivitySignal] = useState(0);
  const lastIdRef = useRef(0);

  useEffect(() => {
    setEvents([]);
    lastIdRef.current = 0;
    if (!runId) {
      setConnection("idle");
      return;
    }

    let source: EventSource | null = null;
    let resumeTimer: number | undefined;
    let disposed = false;

    const handler = (message: MessageEvent<string>) => {
      let event: RunEvent;
      try {
        event = JSON.parse(message.data) as RunEvent;
      } catch {
        return;
      }
      if (!Number.isFinite(event.id)) return;
      lastIdRef.current = Math.max(lastIdRef.current, event.id);
      setEvents((previous) =>
        previous.some((item) => item.id === event.id)
          ? previous
          : [...previous, event].sort((a, b) => a.id - b.id),
      );

      if (INVALIDATING.has(event.type)) {
        void queryClient.invalidateQueries({ queryKey: ["run", runId] });
        void queryClient.invalidateQueries({ queryKey: ["runs"] });
      }
      if (event.type === "interrupt.created" || event.type === "interrupt.answered") {
        void queryClient.invalidateQueries({ queryKey: ["interrupts", runId] });
        void queryClient.invalidateQueries({ queryKey: ["inbox"] });
      }
      if (event.type === "artifact.updated" || event.type === "phase.finished") {
        void queryClient.invalidateQueries({ queryKey: ["diff", runId] });
      }
    };

    // Steps are read from their files: the stream only says that there is more.
    const onStep = (message: MessageEvent<string>) => {
      setActivitySignal((count) => count + 1);
      const { activity } = JSON.parse(message.data) as { step: number; activity: boolean };
      if (!activity) void queryClient.invalidateQueries({ queryKey: ["steps", runId] });
    };
    const onOpen = () => {
      setConnection("live");
      setActivitySignal((count) => count + 1);
      void queryClient.invalidateQueries({ queryKey: ["steps", runId] });
    };

    const connect = () => {
      if (disposed) return;
      source = new EventSource(runEventUrl(runId, lastIdRef.current));
      for (const type of EVENT_TYPES) {
        source.addEventListener(type, handler as EventListener);
      }
      source.addEventListener("step", onStep as EventListener);
      source.onopen = onOpen;
      source.onerror = () => {
        if (disposed) return;
        if (source?.readyState === EventSource.CLOSED) {
          // The browser's own retry (with Last-Event-ID) is exhausted;
          // take over and recreate the stream ourselves.
          setConnection("reconnecting");
          resumeTimer = window.setTimeout(connect, RESUME_DELAY);
        } else {
          // A brief drop: the browser reconnects on its own.
          setConnection("reconnecting");
        }
      };
    };

    connect();

    return () => {
      disposed = true;
      window.clearTimeout(resumeTimer);
      source?.close();
      setConnection("idle");
    };
  }, [runId, queryClient]);

  return { events, connection, activitySignal };
}
