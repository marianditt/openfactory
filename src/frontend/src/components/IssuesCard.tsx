import { CircleDot, ExternalLink, ListChecks } from "lucide-react";
import type { Run } from "../lib/types";
import { Badge } from "./ui/badge";

export function IssuesCard({ run }: { run: Run }) {
  const links = run.issue_links;
  if (links.length === 0) return null;
  // Every issue of one run belongs to one plan and shares its label, so the
  // label names the group once, here — not per row.
  const label = links.find((link) => link.label)?.label ?? null;

  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <ListChecks className="h-3.5 w-3.5 text-glow-soft/80" />
        <span className="text-[11px] font-semibold uppercase tracking-[0.18em] text-ink-faint">
          Filed issues
        </span>
        {label && (
          <span className="rounded-full border border-midnight-600/60 bg-midnight-800/70 px-2 py-0.5 font-mono text-[9.5px] text-ink-faint">
            {label}
          </span>
        )}
        <Badge tone="success" className="ml-auto">
          {links.length}
        </Badge>
      </div>

      <ul className="divide-y divide-midnight-700/40">
        {links.map((link, index) => (
          <li key={link.url} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-4 py-2.5">
            <CircleDot className="h-3.5 w-3.5 shrink-0 text-emerald-400/80" />
            <span className="min-w-0 flex-1 truncate text-[12px] text-ink">
              {link.number ? `#${link.number} ` : ""}
              {link.title || `Issue ${index + 1}`}
            </span>
            <a
              href={link.url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-2 py-1 text-[11px] text-ink-muted transition hover:text-ink"
            >
              Open
              <ExternalLink className="h-3 w-3" />
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}
