// The icon each pipeline phase's card carries.

import {
  Bot,
  ClipboardCheck,
  ClipboardList,
  Code2,
  Eye,
  FilePlus2,
  Flag,
  FlaskConical,
  Gauge,
  GitBranch,
  GitCommitHorizontal,
  GitMerge,
  GitPullRequestArrow,
  ListTodo,
  MessageSquareDot,
  Route,
  ShieldAlert,
  ShieldCheck,
  type LucideIcon,
} from "lucide-react";

export const ICONS: Record<string, LucideIcon> = {
  prepare: ClipboardList,
  orchestrator: Route,
  interview: ListTodo,
  clarify: MessageSquareDot,
  implementer: Code2,
  commit: GitCommitHorizontal,
  rebase: GitBranch,
  checks: ShieldCheck,
  quality: Gauge,
  escalation: ShieldAlert,
  tests: FlaskConical,
  // The implementation reviewer: a bot judges the diff before anything publishes.
  implementation_reviewer: Bot,
  plan_reviewer: Bot,
  publish: GitPullRequestArrow,
  // The human's review of the pull request, after the agent's own.
  pr_review: Eye,
  merge: GitMerge,
  file: FilePlus2,
  confirm: ClipboardCheck,
  done: Flag,
};
