import { Link } from "react-router-dom";
import { ArrowUpRight, MessageSquareDot } from "lucide-react";
import type { Interrupt } from "../lib/types";
import { relativeTime, shortId } from "../lib/format";
import { KindBadge } from "./StatusBadge";
import { BlockedNote, PullRequestLink, RequestText } from "./InterruptRequest";
import { InterruptResponse } from "./InterruptResponse";

function CardHeading({ interrupt, showRunLink }: { interrupt: Interrupt; showRunLink: boolean }) {
  return (
    <div className="flex items-center gap-2">
      <MessageSquareDot className="h-3.5 w-3.5 text-amber-300" />
      <KindBadge kind={interrupt.kind} />
      {showRunLink && (
        <Link
          to={`/runs/${interrupt.run_id}`}
          className="flex items-center gap-0.5 rounded-md border border-midnight-600/60 bg-midnight-800/60 px-1.5 py-0.5 font-mono text-xs text-ink-muted transition hover:text-ink"
        >
          run {shortId(interrupt.run_id)}
          <ArrowUpRight className="h-2.5 w-2.5" />
        </Link>
      )}
      <span className="ml-auto text-xs text-ink-faint">
        {relativeTime(interrupt.created_at)}
      </span>
    </div>
  );
}

export function InterruptCard({
  interrupt,
  showRunLink,
}: {
  interrupt: Interrupt;
  showRunLink: boolean;
}) {
  return (
    <article className="relative overflow-hidden rounded-xl border border-amber-400/25 bg-gradient-to-b from-amber-400/[0.07] to-midnight-900/80 p-3.5 shadow-[0_0_28px_-12px_rgba(251,191,36,0.45)]">
      <div className="absolute inset-y-0 left-0 w-px bg-gradient-to-b from-amber-300/80 to-transparent" />
      <CardHeading interrupt={interrupt} showRunLink={showRunLink} />

      <h3 className="mt-2.5 text-[13px] font-medium leading-snug text-ink">
        {interrupt.title}
      </h3>
      <RequestText interrupt={interrupt} />

      <BlockedNote interrupt={interrupt} />

      <PullRequestLink interrupt={interrupt} />

      <InterruptResponse interrupt={interrupt} />
    </article>
  );
}
