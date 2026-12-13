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

export function useRunEvents(runId: string | null) {
  const queryClient = useQueryClient();
  const [events, setEvents] = useState<RunEvent[]>([]);
  const [connection, setConnection] = useState<ConnectionState>("idle");
  const sourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    setEvents([]);
    if (!runId) {
      setConnection("idle");
      return;
    }

    const source = new EventSource(runEventUrl(runId, 0));
    sourceRef.current = source;

    const handler = (message: MessageEvent<string>) => {
      let event: RunEvent;
      try {
        event = JSON.parse(message.data) as RunEvent;
      } catch {
        return;
      }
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

    for (const type of EVENT_TYPES) {
      source.addEventListener(type, handler as EventListener);
    }
    source.onopen = () => setConnection("live");
    source.onerror = () => setConnection(source.readyState === EventSource.CLOSED ? "idle" : "reconnecting");

    return () => {
      for (const type of EVENT_TYPES) {
        source.removeEventListener(type, handler as EventListener);
      }
      source.close();
      sourceRef.current = null;
      setConnection("idle");
    };
  }, [runId, queryClient]);

  return { events, connection };
}
