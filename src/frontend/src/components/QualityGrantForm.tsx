import { useState } from "react";
import type { FindingRef, QualityGrant } from "../lib/types";
import { Button } from "./ui/button";
import { Input } from "./ui/input";

const keyOf = (finding: FindingRef) => `${finding.rule}\n${finding.file}\n${finding.fingerprint}`;

/** Select findings of a quality escalation and except them, with a reason. */
export function QualityGrantForm({
  findings,
  disabled,
  onGrant,
}: {
  findings: FindingRef[];
  disabled: boolean;
  onGrant: (grant: QualityGrant) => void;
}) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [reason, setReason] = useState("");
  const [expiresOn, setExpiresOn] = useState("");
  const chosen = findings.filter((finding) => selected.has(keyOf(finding)));

  const toggle = (key: string) => {
    const next = new Set(selected);
    if (!next.delete(key)) next.add(key);
    setSelected(next);
  };
  const grant = () =>
    onGrant({
      findings: chosen.map(({ rule, file, fingerprint }) => ({ rule, file, fingerprint })),
      reason: reason.trim(),
      expires_on: expiresOn || null,
    });

  return (
    <fieldset className="mt-2.5 space-y-2 rounded-lg border border-midnight-700/60 p-2.5">
      <legend className="px-1 text-xs font-medium text-ink-muted">Grant exceptions</legend>
      <ul className="max-h-48 space-y-1 overflow-y-auto">
        {findings.map((finding) => (
          <li key={keyOf(finding)}>
            <label className="flex items-start gap-2 text-xs text-ink-muted">
              <input
                type="checkbox"
                checked={selected.has(keyOf(finding))}
                onChange={() => toggle(keyOf(finding))}
              />
              <span className="break-all font-mono">
                {finding.file}
                {finding.line ? `:${finding.line}` : ""} [{finding.rule}]
              </span>
            </label>
          </li>
        ))}
      </ul>
      <Input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason (required)" aria-label="Reason for the exception" className="text-xs" />
      <label className="flex items-center gap-2 text-xs text-ink-faint">
        Expires after (optional)
        <Input type="date" value={expiresOn} onChange={(e) => setExpiresOn(e.target.value)} className="w-40 text-xs" />
      </label>
      <Button variant="outline" size="sm" disabled={disabled || chosen.length === 0 || !reason.trim()} onClick={grant}>
        Grant and continue
      </Button>
    </fieldset>
  );
}
