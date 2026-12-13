import { NavLink } from "react-router-dom";
import {
  Inbox,
  LayoutList,
  PlugZap,
  Settings2,
  ShieldAlert,
  type LucideIcon,
} from "lucide-react";
import { cn } from "../lib/cn";

interface NavItem {
  to: string;
  label: string;
  icon: LucideIcon;
  end?: boolean;
}

const ITEMS: NavItem[] = [
  { to: "/", label: "Runs", icon: LayoutList, end: true },
  { to: "/inbox", label: "Inbox", icon: Inbox },
  { to: "/setup", label: "Setup", icon: PlugZap },
  { to: "/settings", label: "Settings", icon: Settings2 },
];

function Badge({ count }: { count: number }) {
  if (count <= 0) return null;
  return (
    <span className="absolute -right-2.5 -top-1 flex h-4 min-w-[1rem] items-center justify-center rounded-full border border-amber-300/40 bg-amber-400 px-1 text-[9px] font-bold leading-none text-amber-950 shadow-[0_0_10px_1px_rgba(251,191,36,0.55)]">
      {count > 9 ? "9+" : count}
    </span>
  );
}

export function MobileNav({ pending }: { pending: number }) {
  return (
    <nav className="safe-bottom fixed inset-x-0 bottom-0 z-40 border-t border-midnight-700/70 bg-void/95 pt-1.5 backdrop-blur-xl lg:hidden">
      <div className="mx-auto grid max-w-md grid-cols-4 px-2">
        {ITEMS.map((item) => {
          const showBadge = item.to === "/inbox" && pending > 0;
          return (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                cn(
                  "relative flex flex-col items-center gap-1 rounded-xl py-1.5 text-[10px] font-medium tracking-wide transition-colors",
                  isActive ? "text-glow-soft" : "text-ink-faint",
                )
              }
            >
              {({ isActive }) => (
                <>
                  {isActive && (
                    <span className="absolute -top-1.5 h-0.5 w-8 rounded-full bg-glow shadow-[0_0_8px_2px_rgba(111,140,255,0.6)]" />
                  )}
                  <span className="relative">
                    <item.icon className={cn("h-[22px] w-[22px]", showBadge && "animate-pulse")} />
                    <Badge count={showBadge ? pending : 0} />
                  </span>
                  {item.label}
                </>
              )}
            </NavLink>
          );
        })}
      </div>
    </nav>
  );
}

export function SideNav({ pending }: { pending: number }) {
  return (
    <aside className="hidden w-[216px] shrink-0 flex-col gap-1 border-r border-midnight-700/50 bg-void/30 p-3 lg:flex">
      <p className="px-3 pb-2 pt-1 text-[10px] font-semibold uppercase tracking-[0.22em] text-ink-faint">
        Control room
      </p>

      {ITEMS.map((item) => {
        const showBadge = item.to === "/inbox" && pending > 0;
        return (
          <NavLink
            key={item.to}
            to={item.to}
            end={item.end}
            className={({ isActive }) =>
              cn(
                "flex items-center gap-2.5 rounded-xl border px-3 py-2.5 text-[13px] font-medium transition-all",
                isActive
                  ? "border-glow/35 bg-control text-ink shadow-glow-sm"
                  : "border-transparent text-ink-muted hover:bg-midnight-800/50 hover:text-ink",
              )
            }
          >
            <span className="relative">
              <item.icon className={cn("h-4 w-4", showBadge && "animate-pulse text-amber-300")} />
              <Badge count={showBadge ? pending : 0} />
            </span>
            {item.label}
          </NavLink>
        );
      })}

      <div className="mt-auto space-y-2">
        {pending > 0 && (
          <NavLink
            to="/inbox"
            className="flex items-start gap-2 rounded-xl border border-amber-400/30 bg-amber-400/[0.08] p-3 text-amber-200 shadow-[0_0_24px_-10px_rgba(251,191,36,0.6)] transition hover:bg-amber-400/[0.14]"
          >
            <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 animate-pulse" />
            <div className="leading-tight">
              <p className="text-[12px] font-semibold">
                {pending} {pending === 1 ? "decision" : "decisions"} waiting
              </p>
              <p className="mt-0.5 text-[10px] text-amber-200/70">The factory is paused until you answer.</p>
            </div>
          </NavLink>
        )}
        <p className="px-3 text-[10px] leading-relaxed text-ink-faint/70">
          Cockpit-run factory
          <br />
          One job at a time
        </p>
      </div>
    </aside>
  );
}
