import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ArrowRight, Check } from "lucide-react";
import { AccountList } from "../components/setup/AccountList";
import { QualityPicker } from "../components/setup/QualityPicker";
import { RepositoryForm } from "../components/setup/RepositoryForm";
import { useConfig } from "../hooks/useRuns";
import { cn } from "../lib/cn";

function Step({
  number,
  title,
  done,
  open,
  children,
}: {
  number: number;
  title: string;
  done: boolean;
  open: boolean;
  children: ReactNode;
}) {
  return (
    <li className={cn("surface p-4 transition", !open && "opacity-60")} aria-current={open && !done ? "step" : undefined}>
      <div className="flex items-center gap-3">
        <span
          className={cn(
            "flex h-7 w-7 shrink-0 items-center justify-center rounded-full border text-[13px] font-semibold",
            done ? "border-emerald-400/40 bg-emerald-400/15 text-emerald-300" : "border-glow/40 bg-glow/10 text-glow-soft",
          )}
        >
          {done ? <Check aria-label="Done" className="h-4 w-4" /> : number}
        </span>
        <h2 className="text-sm font-semibold text-ink">{title}</h2>
      </div>
      {open && <div className="mt-3 space-y-3">{children}</div>}
    </li>
  );
}

/** The way from a new installation to the first run. */
export default function SetupPage() {
  const { data } = useConfig();
  const account = data?.account_connected ?? false;
  const repository = data?.repo_connected ?? false;

  return (
    <div className="page-shell max-w-2xl space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight text-ink">Set up your factory</h1>
        <p className="mt-1 text-[13px] text-ink-muted">Three short steps, then you can start your first run.</p>
      </div>
      <ol className="space-y-3">
        <Step number={1} title="Connect an AI account" done={account} open>
          <AccountList />
        </Step>
        <Step number={2} title="Connect your repository" done={repository} open={account}>
          <RepositoryForm />
        </Step>
        <Step number={3} title="Choose the quality" done={account && repository} open={account && repository}>
          <QualityPicker />
        </Step>
      </ol>
      {data?.ready && (
        <div className="flex justify-end">
          <Link
            to="/"
            className="inline-flex h-10 items-center gap-2 rounded-lg border border-glow/45 bg-gradient-to-b from-midnight-500 to-midnight-700 px-4 text-sm font-medium text-ink shadow-glow transition hover:shadow-glow-lg"
          >
            Start your first run <ArrowRight className="h-4 w-4" />
          </Link>
        </div>
      )}
    </div>
  );
}
