import { useState } from "react";
import { ArrowDown, ArrowUp, Loader2, Plus, X } from "lucide-react";
import { useAccountModels, useAccounts, useSetAgentModels } from "../hooks/useRuns";
import type { Account, AgentInfo, ModelChoice } from "../lib/types";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { ErrorText } from "./ui/section";

const same = (a: ModelChoice, b: ModelChoice) => a.account === b.account && a.model === b.model;
const SELECT =
  "h-9 min-w-0 rounded-lg border border-midnight-600/70 bg-midnight-900/80 px-2 text-[13px] text-ink outline-none transition focus:border-glow/50 focus:ring-2 focus:ring-glow/20 disabled:opacity-40";
const ICON_BUTTON =
  "rounded-md p-1.5 text-ink-faint transition hover:bg-midnight-800 hover:text-ink disabled:pointer-events-none disabled:opacity-30";

function AddModel({
  accounts,
  chosen,
  onAdd,
}: {
  accounts: Account[];
  chosen: ModelChoice[];
  onAdd: (choice: ModelChoice) => void;
}) {
  const [picked, setPicked] = useState<string>();
  const [model, setModel] = useState("");
  const account = picked ?? accounts[0]?.name;
  const models = useAccountModels(account);
  const free = (models.data ?? []).filter(
    ({ id }) => !chosen.some((choice) => same(choice, { account, model: id })),
  );
  const note = free.find(({ id }) => id === model)?.note;

  return (
    <div className="space-y-2">
      <div className="flex flex-col gap-2 sm:flex-row">
        <select
          aria-label="AI account"
          value={account}
          onChange={(event) => {
            setPicked(event.target.value);
            setModel("");
          }}
          className={SELECT}
        >
          {accounts.map(({ name, label }) => (
            <option key={name} value={name}>
              {label}
            </option>
          ))}
        </select>
        <select
          aria-label="Model"
          value={model}
          disabled={!models.data}
          onChange={(event) => setModel(event.target.value)}
          className={`${SELECT} flex-1`}
        >
          <option value="">{models.isLoading ? "Loading models…" : "Choose a model"}</option>
          {free.map(({ id }) => (
            <option key={id} value={id}>
              {id}
            </option>
          ))}
        </select>
        <Button
          variant="outline"
          size="sm"
          className="h-9"
          disabled={!model}
          onClick={() => {
            onAdd({ account, model });
            setModel("");
          }}
        >
          <Plus className="h-3.5 w-3.5" /> Add
        </Button>
      </div>
      {note && <p className="text-xs text-amber-200">{note}</p>}
      <ErrorText error={models.error} />
    </div>
  );
}

/** One agent's models in the order they are tried. */
export function ModelList({ agent }: { agent: AgentInfo }) {
  const accounts = useAccounts();
  const save = useSetAgentModels();
  const [draft, setDraft] = useState<ModelChoice[] | null>(null);
  const models = draft ?? agent.models;
  const connected = (accounts.data ?? []).filter((account) => account.connected);

  const move = (index: number, by: number) => {
    const next = [...models];
    [next[index], next[index + by]] = [next[index + by], next[index]];
    setDraft(next);
  };

  return (
    <div className="space-y-2">
      <ol className="space-y-1.5">
        {models.map((choice, index) => {
          const account = accounts.data?.find(({ name }) => name === choice.account);
          return (
            <li
              key={`${choice.account} ${choice.model}`}
              className="flex items-center gap-2 rounded-lg border border-midnight-700/50 bg-midnight-900/60 py-1 pl-3 pr-1"
            >
              <span className="w-4 shrink-0 text-xs text-ink-faint">{index + 1}</span>
              <span className="min-w-0 flex-1 truncate text-[13px] text-ink">
                {choice.model}
                <span className="text-ink-faint"> · {account?.label ?? choice.account}</span>
              </span>
              {account && !account.connected && <Badge tone="warning">Not connected</Badge>}
              <button type="button" aria-label={`Move ${choice.model} up`} disabled={index === 0} onClick={() => move(index, -1)} className={ICON_BUTTON}>
                <ArrowUp className="h-3.5 w-3.5" />
              </button>
              <button type="button" aria-label={`Move ${choice.model} down`} disabled={index === models.length - 1} onClick={() => move(index, 1)} className={ICON_BUTTON}>
                <ArrowDown className="h-3.5 w-3.5" />
              </button>
              <button type="button" aria-label={`Remove ${choice.model}`} onClick={() => setDraft(models.filter((item) => !same(item, choice)))} className={ICON_BUTTON}>
                <X className="h-3.5 w-3.5" />
              </button>
            </li>
          );
        })}
      </ol>
      {connected.length > 0 ? (
        <AddModel accounts={connected} chosen={models} onAdd={(choice) => setDraft([...models, choice])} />
      ) : (
        <p className="text-xs text-ink-faint">Connect an AI account to choose models.</p>
      )}
      {draft && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            size="sm"
            disabled={draft.length === 0 || save.isPending}
            onClick={() => save.mutate({ name: agent.name, models: draft }, { onSuccess: () => setDraft(null) })}
          >
            {save.isPending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {save.isPending ? "Trying the models…" : "Save"}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            disabled={save.isPending}
            onClick={() => {
              save.reset();
              setDraft(null);
            }}
          >
            Undo
          </Button>
          {draft.length === 0 && <p className="text-xs text-amber-200">Add at least one model.</p>}
        </div>
      )}
      <ErrorText error={save.error} />
    </div>
  );
}
