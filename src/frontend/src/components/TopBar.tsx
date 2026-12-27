import { Link } from "react-router-dom";
import { Boxes, PlugZap } from "lucide-react";
import type { PublicConfig } from "../lib/types";

export function TopBar({ config }: { config?: PublicConfig }) {
  return (
    <header className="sticky top-0 z-30 flex h-14 shrink-0 items-center gap-3 border-b border-midnight-700/60 bg-void/80 px-3 backdrop-blur-xl sm:px-5">
      <Link to="/" className="flex items-center gap-2.5">
        <div className="relative flex h-8 w-8 items-center justify-center rounded-xl border border-glow/40 bg-gradient-to-br from-midnight-600 to-midnight-900 shadow-glow">
          <Boxes className="h-4 w-4 text-glow-soft" />
          <div className="absolute inset-0 rounded-xl bg-glow/10 blur-md" />
        </div>
        <div className="leading-tight">
          <div className="flex items-baseline gap-2">
            <span className="text-[14px] font-semibold tracking-tight text-ink glow-text">
              OpenFactory
            </span>
            {config?.version ? (
              <span className="hidden rounded-full border border-midnight-600/60 px-1.5 py-px text-xs font-medium tracking-[0.12em] text-ink-faint sm:inline">
                v{config.version.replace(/^v/, "")}
              </span>
            ) : null}
          </div>
          <div className="hidden text-xs uppercase tracking-[0.22em] text-ink-faint sm:block">
            your software factory
          </div>
        </div>
      </Link>

      <div className="ml-auto flex items-center gap-1.5 sm:gap-2">
        {config && !config.ready && (
          <Link
            to="/setup"
            className="hidden items-center gap-2 rounded-lg border border-amber-400/35 bg-amber-400/10 px-2.5 py-1.5 text-xs text-amber-200 shadow-glow-sm transition hover:bg-amber-400/15 xl:flex"
          >
            <PlugZap className="h-3.5 w-3.5" />
            <span>Finish setup</span>
          </Link>
        )}
      </div>
    </header>
  );
}
