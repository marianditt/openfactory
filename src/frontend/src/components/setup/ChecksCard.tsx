import { useEffect, useState } from "react";
import { Loader2, Plus, RefreshCw, Save, ShieldCheck, Trash2 } from "lucide-react";
import { useDiscoverRepoChecks, useRepoChecks, useSaveRepoChecks } from "../../hooks/useRuns";
import type { RepoCheck, RepoChecksConfig } from "../../lib/types";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { ErrorText, Section } from "../ui/section";

// Rows carry a client-only stable identity (`rowId`). Keying a row by its
// editable `name` remounted it on every keystroke, stealing focus from the
// name input; the row id must never change while the fields are edited.
type CheckRow = RepoCheck & { rowId: string };

let checkRowSeq = 0;
const newCheckRow = (check: RepoCheck): CheckRow => ({ ...check, rowId: `check-row-${++checkRowSeq}` });

const toRepoChecks = (rows: CheckRow[]): RepoCheck[] => rows.map(({ rowId: _rowId, ...check }) => check);

export function ChecksCard({ repo }: { repo: string | null }) {
  const checksQuery = useRepoChecks(repo);
  const save = useSaveRepoChecks(repo);
  const discover = useDiscoverRepoChecks(repo);
  const [rows, setRows] = useState<CheckRow[]>([]);
  const [setupCommand, setSetupCommand] = useState("");
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (checksQuery.data) {
      setRows(checksQuery.data.checks.map((check) => newCheckRow(check)));
      setSetupCommand(checksQuery.data.setup_command);
      setDirty(false);
    }
  }, [checksQuery.data]);

  const update = (index: number, patch: Partial<RepoCheck>) => {
    setRows((prev) => prev.map((row, i) => (i === index ? { ...row, ...patch } : row)));
    setDirty(true);
  };
  const remove = (index: number) => {
    setRows((prev) => prev.filter((_, i) => i !== index));
    setDirty(true);
  };
  const add = () => {
    setRows((prev) => [...prev, newCheckRow({ name: `check-${prev.length + 1}`, command: "", stage: "precommit", source: "manual" })]);
    setDirty(true);
  };

  return (
    <Section icon={ShieldCheck} title="Checks">
        <p className="text-xs leading-relaxed text-ink-faint">
          Commands that every change has to pass before you review it, such as tests and linting.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => discover.mutate()} disabled={!repo || discover.isPending}>
            {discover.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />} Find checks
          </Button>
          <Button variant="outline" size="sm" onClick={add} disabled={!repo}><Plus className="h-3.5 w-3.5" /> Add check</Button>
          <Button variant={dirty ? "primary" : "outline"} size="sm" onClick={() => save.mutate({ checks: toRepoChecks(rows), setup_command: setupCommand } satisfies RepoChecksConfig)} disabled={!repo || save.isPending || !dirty}>
            {save.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Save className="h-3.5 w-3.5" />} Save
          </Button>
        </div>
        <div className="space-y-1">
          <label htmlFor="checks-setup" className="text-xs font-medium text-ink-muted">Preparation command (optional)</label>
          <textarea
            id="checks-setup"
            value={setupCommand}
            onChange={(e) => { setSetupCommand(e.target.value); setDirty(true); }}
            placeholder="make install"
            rows={3}
            className="w-full rounded-lg border border-midnight-600/70 bg-midnight-900/80 p-2 font-mono text-xs text-ink placeholder:text-ink-faint"
          />
          <p className="text-xs text-ink-faint">Runs once before the checks, for example to install dependencies. Languages and tools need no command: the agents list them in your project, and OpenFactory installs them.</p>
        </div>

        {checksQuery.isLoading && <p className="text-xs text-ink-faint">Loading checks…</p>}
        <ErrorText error={checksQuery.error} />
        <ErrorText error={discover.error} />
        <ErrorText error={save.error} />

        <div className="space-y-2">
          {rows.length === 0 ? (
            <div className="rounded-lg border border-midnight-700/50 bg-midnight-950/40 px-3 py-4 text-xs text-ink-faint">
              No checks yet. <span className="text-ink-muted">Find checks</span> looks for the usual ones in your repository.
            </div>
          ) : (
            rows.map((row, index) => (
              <div key={row.rowId} className="grid gap-2 rounded-lg border border-midnight-700/50 bg-midnight-950/40 p-2.5 sm:grid-cols-[160px_1fr_150px_40px] sm:items-center">
                <Input value={row.name} onChange={(e) => update(index, { name: e.target.value })} placeholder="name" className="font-mono text-xs" />
                <Input value={row.command} onChange={(e) => update(index, { command: e.target.value })} placeholder="command (e.g. make test)" className="font-mono text-xs" />
                <select aria-label="When it runs" value={row.stage} onChange={(e) => update(index, { stage: e.target.value as RepoCheck["stage"] })} className="h-9 rounded-lg border border-midnight-600/70 bg-midnight-900/80 px-2 text-xs text-ink">
                  <option value="precommit">First</option>
                  <option value="prepush">After the others</option>
                </select>
                <button type="button" onClick={() => remove(index)} className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-midnight-700/60 text-ink-faint hover:border-rose-400/40 hover:text-rose-300" aria-label="Remove check">
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            ))
          )}
        </div>
    </Section>
  );
}
