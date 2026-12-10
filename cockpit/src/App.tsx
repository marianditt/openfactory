import { useEffect, useState } from "react";
import { CloudOff } from "lucide-react";
import { Composer } from "./components/Composer";
import { EmptyState } from "./components/EmptyState";
import { RightPanel } from "./components/RightPanel";
import { RunDetail } from "./components/RunDetail";
import { RunList } from "./components/RunList";
import { TopBar } from "./components/TopBar";
import { useConfig, useInbox, useRuns } from "./hooks/useRuns";
import { useRunEvents } from "./hooks/useRunEvents";

export default function App() {
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const runs = useRuns();
  const config = useConfig();
  const inbox = useInbox();
  const { events, connection } = useRunEvents(selectedId);

  useEffect(() => {
    if (selectedId || !runs.data?.length) return;
    const preferred =
      runs.data.find((run) => run.status === "needs_input") ??
      runs.data.find((run) => run.status === "running") ??
      runs.data.find((run) => run.status === "queued") ??
      runs.data[0];
    setSelectedId(preferred.id);
  }, [runs.data, selectedId]);

  // If the selected run disappears from the list (e.g. backend reset), recover.
  useEffect(() => {
    if (selectedId && runs.data && !runs.data.some((run) => run.id === selectedId)) {
      setSelectedId(runs.data[0]?.id ?? null);
    }
  }, [runs.data, selectedId]);

  return (
    <div className="flex h-screen flex-col overflow-hidden">
      <TopBar
        config={config.data}
        connection={selectedId ? connection : "idle"}
        pending={inbox.data?.length ?? 0}
      />

      <main className="grid min-h-0 flex-1 gap-3 p-3 lg:grid-cols-[300px_minmax(0,1fr)] xl:grid-cols-[320px_minmax(0,1fr)_400px]">
        <aside className="flex min-h-0 flex-col gap-3">
          <div className="shrink-0">
            <Composer onCreated={(run) => setSelectedId(run.id)} />
          </div>

          {runs.isError ? (
            <div className="surface flex flex-col items-center gap-2 px-4 py-8 text-center">
              <CloudOff className="h-5 w-5 text-rose-300" />
              <p className="text-[11px] text-ink-muted">Backend unreachable</p>
              <p className="text-[10px] text-ink-faint">
                Start it with <span className="font-mono">make dev-backend</span>
              </p>
            </div>
          ) : (
            <RunList
              runs={runs.data ?? []}
              selectedId={selectedId}
              onSelect={setSelectedId}
            />
          )}
        </aside>

        <section className="min-h-0 min-w-0">
          {selectedId ? (
            <RunDetail runId={selectedId} events={events} connection={connection} />
          ) : (
            <EmptyState config={config.data} />
          )}
        </section>

        <aside className="hidden min-h-0 xl:flex xl:flex-col">
          <RightPanel runId={selectedId} />
        </aside>
      </main>
    </div>
  );
}
