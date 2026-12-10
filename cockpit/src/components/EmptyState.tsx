import { Boxes, Command, GitPullRequest, MessageSquareDot, Sparkles } from "lucide-react";
import type { PublicConfig } from "../lib/types";

export function EmptyState({ config }: { config?: PublicConfig }) {
  return (
    <div className="relative flex h-full flex-col items-center justify-center overflow-hidden px-8 text-center">
      <div className="pointer-events-none absolute inset-0 grid-bg opacity-40 [mask-image:radial-gradient(ellipse_at_center,black,transparent_72%)]" />

      <div className="relative mb-7">
        <div className="absolute inset-0 rounded-[28px] bg-glow/20 blur-3xl" />
        <div className="relative flex h-20 w-20 items-center justify-center rounded-[24px] border border-glow/35 bg-gradient-to-br from-midnight-700 to-midnight-950 shadow-glow-lg">
          <Boxes className="h-8 w-8 text-glow-soft" />
        </div>
        <span className="absolute -right-3 -top-3 flex h-6 w-6 items-center justify-center rounded-full border border-midnight-600 bg-midnight-900 shadow-glow">
          <Sparkles className="h-3 w-3 text-glow-soft" />
        </span>
      </div>

      <h1 className="text-xl font-semibold tracking-tight text-ink">
        Control room <span className="text-glow-soft glow-text">idle</span>
      </h1>
      <p className="mt-2 max-w-sm text-sm leading-relaxed text-ink-muted">
        Dispatch a task from the left. OpenFactory plans it, asks you when it needs a
        decision, and returns a reviewable change.
      </p>

      <div className="mt-8 grid w-full max-w-md gap-2 text-left">
        {[
          { icon: Command, title: "Dispatch a run", body: "Describe the change you want." },
          {
            icon: MessageSquareDot,
            title: "Answer in the cockpit",
            body: "Agent questions arrive as interrupts — never as terminal prompts.",
          },
          {
            icon: GitPullRequest,
            title: "Review the diff",
            body: "Every run commits to an isolated workspace.",
          },
        ].map((item) => (
          <div
            key={item.title}
            className="flex items-start gap-3 rounded-xl border border-midnight-700/50 bg-midnight-900/50 px-3.5 py-3"
          >
            <item.icon className="mt-0.5 h-4 w-4 shrink-0 text-glow-soft/80" />
            <div>
              <p className="text-[12px] font-medium text-ink">{item.title}</p>
              <p className="mt-0.5 text-[11px] leading-relaxed text-ink-faint">{item.body}</p>
            </div>
          </div>
        ))}
      </div>

      <div className="mt-6 flex items-center gap-2 text-[10px] uppercase tracking-[0.16em] text-ink-faint">
        <span className="h-1.5 w-1.5 rounded-full bg-emerald-400/80" />
        {config
          ? `${config.model_connector} · ${config.coder_model}`
          : "connecting to gateway"}
      </div>
    </div>
  );
}
