import {
  Ban,
  CheckCircle2,
  Clock3,
  Loader2,
  MessageSquareDot,
  XCircle,
  type LucideIcon,
} from "lucide-react";
import type { InterruptKind, RunStatus } from "../lib/types";
import { Badge } from "./ui/badge";
import { cn } from "../lib/cn";

const RUN: Record<RunStatus, { label: string; tone: "neutral" | "accent" | "warning" | "success" | "danger"; icon: LucideIcon; spin?: boolean }> = {
  queued: { label: "Queued", tone: "neutral", icon: Clock3 },
  running: { label: "Running", tone: "accent", icon: Loader2, spin: true },
  needs_input: { label: "Needs input", tone: "warning", icon: MessageSquareDot },
  succeeded: { label: "Succeeded", tone: "success", icon: CheckCircle2 },
  failed: { label: "Failed", tone: "danger", icon: XCircle },
  cancelled: { label: "Cancelled", tone: "neutral", icon: Ban },
};

export function StatusBadge({ status, className }: { status: RunStatus; className?: string }) {
  const meta = RUN[status];
  const Icon = meta.icon;
  return (
    <Badge tone={meta.tone} className={cn("uppercase", className)}>
      <Icon className={cn("h-3 w-3", meta.spin && "animate-spin")} />
      {meta.label}
    </Badge>
  );
}

export function StatusDot({ status }: { status: RunStatus }) {
  const color = {
    queued: "bg-slate-500",
    running: "bg-glow animate-pulse",
    needs_input: "bg-amber-400 animate-pulse",
    succeeded: "bg-emerald-400",
    failed: "bg-rose-400",
    cancelled: "bg-slate-500",
  }[status];
  return (
    <span className="relative flex h-2 w-2">
      {status === "running" && (
        <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-glow/60" />
      )}
      <span className={cn("relative inline-flex h-2 w-2 rounded-full", color)} />
    </span>
  );
}

const KIND: Record<InterruptKind, { label: string; tone: "warning" | "accent" | "info" }> = {
  agent_question: { label: "Question", tone: "warning" },
  clarify: { label: "Question", tone: "warning" },
  escalation: { label: "Your decision", tone: "accent" },
  plan_confirm: { label: "Your plan", tone: "accent" },
  pr_review: { label: "Your review", tone: "info" },
  blocked: { label: "AI account", tone: "warning" },
};

export function KindBadge({ kind }: { kind: InterruptKind }) {
  const meta = KIND[kind];
  return <Badge tone={meta.tone}>{meta.label}</Badge>;
}
