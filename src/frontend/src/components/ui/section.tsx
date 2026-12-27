import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ArrowLeft, type LucideIcon } from "lucide-react";

/** The top of a settings page: the way back, a title, and one line about it. */
export function PageHeader({
  icon: Icon,
  title,
  description,
}: {
  icon: LucideIcon;
  title: string;
  description: string;
}) {
  return (
    <>
      <Link
        to="/settings"
        className="inline-flex items-center gap-1.5 text-xs font-medium text-ink-faint transition hover:text-ink-muted"
      >
        <ArrowLeft className="h-3.5 w-3.5" /> Settings
      </Link>
      <div className="flex items-center gap-3">
        <div className="flex h-10 w-10 items-center justify-center rounded-xl border border-midnight-600/70 bg-control shadow-glow-sm">
          <Icon className="h-[18px] w-[18px] text-glow-soft" />
        </div>
        <div className="min-w-0 flex-1">
          <h1 className="text-lg font-semibold tracking-tight text-ink">{title}</h1>
          <p className="text-xs text-ink-faint">{description}</p>
        </div>
      </div>
    </>
  );
}

/** One titled card. */
export function Section({
  icon: Icon,
  title,
  aside,
  children,
}: {
  icon: LucideIcon;
  title: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="surface overflow-hidden">
      <div className="flex items-center gap-2 border-b border-midnight-700/50 px-4 py-2.5">
        <Icon className="h-3.5 w-3.5 text-glow-soft/80" />
        <h2 className="text-xs font-semibold uppercase tracking-[0.18em] text-ink-faint">{title}</h2>
        {aside && <div className="ml-auto">{aside}</div>}
      </div>
      <div className="space-y-3 p-3">{children}</div>
    </section>
  );
}

export function ErrorText({ error }: { error: Error | null }) {
  return error ? (
    <p role="alert" className="text-xs text-rose-300">
      {error.message}
    </p>
  ) : null;
}
