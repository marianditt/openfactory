import { Link, Navigate, useParams } from "react-router-dom";
import { ArrowLeft, Download, FlaskConical, Gauge, ListChecks, Loader2, type LucideIcon } from "lucide-react";
import { Badge } from "../components/ui/badge";
import { ErrorText, Section } from "../components/ui/section";
import { useReports } from "../hooks/useRuns";
import { useRunEvents } from "../hooks/useRunEvents";
import { reportUrl } from "../lib/api";
import { duration, relativeTime } from "../lib/format";
import type { GateRound, GateStep } from "../lib/types";

const GATES: Record<GateRound["gate"], { title: string; icon: LucideIcon }> = {
  checks: { title: "Checks", icon: ListChecks },
  quality: { title: "Quality", icon: Gauge },
  tests: { title: "Tests", icon: FlaskConical },
};

const STEP_NAMES: Record<string, string> = {
  "test-files": "Test files",
  "source-files": "Source files",
  analyzers: "Analyzers",
};

/** "7 passed, 2 skipped" or "1 of 4 failed"; empty when the tests do not explain how it ended. */
function testOutcome({ passed, tests }: GateStep): string {
  if (!tests || tests.total === 0 || (tests.failed === 0 && !passed)) return "";
  const { total, failed, skipped } = tests;
  const ran = failed > 0 ? `${failed} of ${total} failed` : `${total - skipped} passed`;
  return skipped > 0 ? `${ran}, ${skipped} skipped` : ran;
}

function outcome(step: GateStep): string {
  const tests = testOutcome(step);
  if (tests) return tests;
  if (step.passed) return "Passed";
  if (step.findings > 0) return `${step.findings} ${step.findings === 1 ? "finding" : "findings"}`;
  // Without an exit code, a step that ran was stopped for taking too long.
  return step.exit_code === null && step.seconds !== null ? "Took too long" : "Failed";
}

function ReportLink({ href, name, label, text }: { href: string; name: string; label: string; text: string }) {
  return (
    <a
      href={href}
      download={name}
      aria-label={label}
      className="flex shrink-0 items-center gap-1.5 rounded-lg border border-midnight-700/60 px-3 py-2 text-xs font-medium text-ink-muted transition hover:text-ink"
    >
      <Download className="h-3.5 w-3.5" />
      {text}
    </a>
  );
}

function Round({ runId, round }: { runId: string; round: GateRound }) {
  const { title, icon } = GATES[round.gate];
  const [label, tone] = round.unavailable
    ? (["Could not run", "warning"] as const)
    : round.passed
      ? (["Passed", "success"] as const)
      : (["Failed", "danger"] as const);
  return (
    <Section
      icon={icon}
      title={title}
      aside={
        <span className="flex items-center gap-2 text-xs text-ink-faint">
          {relativeTime(round.finished_at)}
          <Badge tone={tone}>{label}</Badge>
        </span>
      }
    >
      <ul className="space-y-2">
        {round.steps.map((step) => {
          const name = round.gate === "quality" ? (STEP_NAMES[step.name] ?? step.name) : step.name;
          return (
            <li key={step.output} className="flex items-center gap-3 px-1">
              <div className="min-w-0 flex-1">
                <p className="truncate text-[13px] text-ink">{name}</p>
                <p className={step.passed ? "text-xs text-ink-faint" : "text-xs text-rose-300"}>
                  {outcome(step)}
                  {step.seconds !== null && ` · ${duration(step.seconds)}`}
                </p>
              </div>
              {step.results && (
                <ReportLink
                  href={reportUrl(runId, round.id, step.results)}
                  name={`${round.id}-${step.results}`}
                  label={`Download ${title} results: ${name}`}
                  text="Results"
                />
              )}
              <ReportLink
                href={reportUrl(runId, round.id, step.output)}
                name={`${round.id}-${step.output}`}
                label={`Download ${title} report: ${name}`}
                text="Download"
              />
            </li>
          );
        })}
      </ul>
    </Section>
  );
}

function Reports({ runId }: { runId: string }) {
  const { events } = useRunEvents(runId);
  const reports = useReports(runId, events.filter((event) => event.data.report).length);
  const newestFirst = [...(reports.data ?? [])].reverse();

  return (
    <div className="page-shell space-y-3">
      <Link
        to={`/runs/${runId}`}
        className="inline-flex items-center gap-1.5 text-xs font-medium text-ink-faint transition hover:text-ink-muted"
      >
        <ArrowLeft className="h-3.5 w-3.5" /> Back to the run
      </Link>
      <div>
        <h1 className="text-lg font-semibold tracking-tight text-ink">Reports</h1>
        <p className="text-xs text-ink-faint">What the checks, quality, and tests found, newest first.</p>
      </div>
      <ErrorText error={reports.error} />
      {reports.isLoading && <Loader2 className="h-4 w-4 animate-spin text-ink-faint" />}
      {reports.data?.length === 0 && (
        <p className="text-[13px] text-ink-muted">Nothing has been checked in this run yet.</p>
      )}
      {newestFirst.map((round) => (
        <Round key={round.id} runId={runId} round={round} />
      ))}
    </div>
  );
}

export default function ReportsPage() {
  const { runId } = useParams<{ runId: string }>();
  return runId ? <Reports runId={runId} /> : <Navigate to="/" replace />;
}
