import { useState, type SyntheticEvent } from "react";
import { ShieldOff, Trash2 } from "lucide-react";
import {
  useAddQualityException,
  useQualityExceptions,
  useRevokeQualityException,
} from "../../hooks/useRuns";
import type { QualityException, QualityExceptionInput } from "../../lib/types";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { ErrorText, Section } from "../ui/section";

const EMPTY = { rule: "", path: "", reason: "", expiresOn: "" };

/** An empty rule excepts every rule under the path. */
function toInput({ rule, path, reason, expiresOn }: typeof EMPTY): QualityExceptionInput {
  const common = { path: path.trim(), reason: reason.trim(), expires_on: expiresOn || null };
  return rule ? { ...common, scope: "rule", rule } : { ...common, scope: "path" };
}

function AddException({ repo }: { repo: string }) {
  const add = useAddQualityException(repo);
  const [form, setForm] = useState(EMPTY);
  const field = (name: keyof typeof EMPTY) => ({
    value: form[name],
    onChange: (e: { target: { value: string } }) => setForm({ ...form, [name]: e.target.value }),
  });
  const submit = (event: SyntheticEvent) => {
    event.preventDefault();
    add.mutate(toInput(form), { onSuccess: () => setForm(EMPTY) });
  };

  return (
    <form onSubmit={submit} className="space-y-2">
      <div className="grid gap-2 sm:grid-cols-[180px_1fr_160px]">
        <select aria-label="Rule" {...field("rule")} className="h-9 rounded-lg border border-midnight-600/70 bg-midnight-900/80 px-2 text-xs text-ink">
          <option value="">All rules</option>
          <option value="complexity">complexity</option>
          <option value="function-length">function-length</option>
          <option value="parameters">parameters</option>
          <option value="duplication">duplication</option>
        </select>
        <Input {...field("path")} required placeholder="Path pattern, e.g. vendor/**" aria-label="Path pattern" className="font-mono text-xs" />
        <Input {...field("expiresOn")} type="date" aria-label="Expires after (optional)" className="text-xs" />
      </div>
      <Input {...field("reason")} required placeholder="Reason (required)" aria-label="Reason" className="text-xs" />
      <Button type="submit" variant="outline" size="sm" disabled={add.isPending || !form.path.trim() || !form.reason.trim()}>
        Add exception
      </Button>
      <ErrorText error={add.error} />
    </form>
  );
}

function ExceptionRow({ item, onRevoke }: { item: QualityException; onRevoke: () => void }) {
  const target = item.scope === "finding" ? item.file : item.path;
  return (
    <li className="flex items-start gap-2 rounded-lg border border-midnight-700/50 bg-midnight-950/40 p-2.5 text-xs">
      <div className="min-w-0 flex-1">
        <p className="break-all font-mono text-ink">
          {item.scope}: {target} [{item.rule ?? "all rules"}]
        </p>
        <p className="text-ink-muted">{item.reason}</p>
        <p className="text-ink-faint">
          Added {item.created_at.slice(0, 10)} · {item.expires_on ? `expires after ${item.expires_on}` : "no expiry"}
        </p>
      </div>
      <button type="button" onClick={onRevoke} aria-label="Revoke exception" className="text-ink-faint hover:text-rose-300">
        <Trash2 className="h-3.5 w-3.5" />
      </button>
    </li>
  );
}

export function QualityExceptionsCard({ repo }: { repo: string }) {
  const exceptions = useQualityExceptions(repo);
  const revoke = useRevokeQualityException(repo);

  return (
    <Section icon={ShieldOff} title="Quality exceptions">
      <p className="text-xs leading-relaxed text-ink-faint">
        Quality findings that do not block a change. Single findings are excepted when the quality gate asks you.
      </p>
      <AddException repo={repo} />
      <ErrorText error={exceptions.error} />
      <ErrorText error={revoke.error} />
      <ul className="space-y-2">
        {(exceptions.data ?? []).map((item) => (
          <ExceptionRow key={item.id} item={item} onRevoke={() => revoke.mutate(item.id)} />
        ))}
      </ul>
    </Section>
  );
}
