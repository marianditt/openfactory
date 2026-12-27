import { useState } from "react";
import { Loader2 } from "lucide-react";
import { useConfig, useSetQuality } from "../../hooks/useRuns";
import { cn } from "../../lib/cn";
import type { Quality } from "../../lib/types";
import { ConfirmDialog } from "../ui/dialog";
import { ErrorText } from "../ui/section";

const LEVELS: { id: Quality; label: string; description: string }[] = [
  { id: "economical", label: "Economical", description: "Free and low-cost models first." },
  { id: "balanced", label: "Balanced", description: "Strong models where they matter most." },
  { id: "best", label: "Best quality", description: "The strongest models. Uses your limits faster." },
];

/** One choice that sets the models of every agent. */
export function QualityPicker() {
  const config = useConfig();
  const save = useSetQuality();
  const [replacing, setReplacing] = useState<Quality | null>(null);
  const current = config.data?.quality ?? null;
  const connected = config.data?.account_connected ?? false;
  const shown = save.isPending ? save.variables : current;

  const choose = (quality: Quality) => {
    // Without a level the user chose models one by one: don't discard them silently.
    if (current === null) setReplacing(quality);
    else save.mutate(quality);
  };

  return (
    <div className="space-y-2">
      <div role="radiogroup" aria-label="Quality" className="grid gap-2 sm:grid-cols-3">
        {LEVELS.map((level) => (
          <button
            key={level.id}
            type="button"
            role="radio"
            aria-checked={shown === level.id}
            disabled={!connected || save.isPending}
            onClick={() => choose(level.id)}
            className={cn(
              "rounded-xl border p-3 text-left transition disabled:cursor-not-allowed",
              shown === level.id
                ? "border-glow/50 bg-glow/10"
                : "border-midnight-700/60 bg-midnight-950/40 hover:border-glow/30",
              !connected && "opacity-50",
            )}
          >
            <span className="block text-sm font-medium text-ink">{level.label}</span>
            <span className="mt-1 block text-xs leading-relaxed text-ink-faint">{level.description}</span>
          </button>
        ))}
      </div>
      {!connected && <p className="text-xs text-ink-faint">Connect an AI account first.</p>}
      {connected && current === null && !save.isPending && (
        <p className="text-xs text-ink-faint">You chose your own models. A quality level replaces them.</p>
      )}
      {save.isPending && (
        <p role="status" className="flex items-center gap-2 text-xs text-ink-muted">
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> Trying the models with your accounts…
        </p>
      )}
      <ErrorText error={save.error} />
      {replacing && (
        <ConfirmDialog
          title="Replace your own model choices?"
          confirm="Replace"
          onConfirm={() => save.mutate(replacing)}
          onClose={() => setReplacing(null)}
        >
          The quality level sets the models of every agent, so the lists you made are lost.
        </ConfirmDialog>
      )}
    </div>
  );
}
