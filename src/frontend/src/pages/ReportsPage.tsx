import { Link, Navigate, useParams } from "react-router-dom";
import { ArrowLeft, Download, FlaskConical, Gauge, ListChecks, Loader2, type LucideIcon } from "lucide-react";
import { Badge } from "../components/ui/badge";
import { ErrorText, Section } from "../components/ui/section";
import { useReports } from "../hooks/useRuns";
import { useRunEvents } from "../hooks/useRunEvents";
import { reportUrl } from "../lib/api";
import { duration, relativeTime } from "../lib/format";
import type { Command, StepResult } from "../lib/types";

const GATES: Record<string, { title: string; icon: LucideIcon }> = {
  checks: { title: "Checks", icon: ListChecks },
  quality: { title: "Quality", icon: Gauge },
  tests: { title: "Tests", icon: FlaskConical },
};

const STATUSES = {
  ok: ["Passed", "success"],
  failed: ["Failed", "danger"],
  unavailable: ["Could not run", "warning"],
  skipped: ["Skipped", "neutral"],
} as const;

/** "7 passed, 2 skipped" or "1 of 4 failed"; empty when the tests do not explain how it ended. */
function testOutcome({ exit_code, tests }: Command): string {
  if (!tests || tests.total === 0 || (tests.failed === 0 && exit_code !== 0)) return "";
  const { total, failed, skipped } = tests;
  const ran = failed > 0 ? `${failed} of ${total} failed` : `${total - skipped} passed`;
  return skipped > 0 ? `${ran}, ${skipped} skipped` : ran;
}

function outcome(command: Command): string {
  const tests = testOutcome(command);
  if (tests) return tests;
  if (command.exit_code === 0) return "Passed";
  // Without an exit code, a command that ran was stopped for taking too long.
  return command.exit_code === null && command.seconds !== null ? "Took too long" : "Failed";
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

function Gate({ runId, file, result }: { runId: string; file: string; result: StepResult }) {
  const step = file.split("/")[0];
  const { title, icon } = GATES[step.slice(step.indexOf("-") + 1)];
  const [label, tone] = STATUSES[result.status];
  const link = (name: string, kind: string, of: string, text: string) => (
    <ReportLink
      href={reportUrl(runId, step, name)}
      name={`${step}-${name}`}
      label={`Download ${title} ${kind}: ${of}`}
      text={text}
    />
  );
  return (
    <Section
      icon={icon}
      title={title}
      aside={
        <span className="flex items-center gap-2 text-xs text-ink-faint">
          {relativeTime(result.time)}
          <Badge tone={tone}>{label}</Badge>
        </span>
      }
    >
      {result.commands.length === 0 && (
        <div className="flex items-center gap-3 px-1">
          <p className="min-w-0 flex-1 text-[13px] text-ink-muted">{result.summary.join("\n")}</p>
          {result.problems.length > 0 && link("result.json", "report", "Problems", "Download")}
        </div>
      )}
      <ul className="space-y-2">
        {result.commands.map((command, index) => (
          <li key={index} className="flex items-center gap-3 px-1">
            <div className="min-w-0 flex-1">
              <p className="truncate text-[13px] text-ink">{command.name}</p>
              <p className={command.exit_code === 0 ? "text-xs text-ink-faint" : "text-xs text-rose-300"}>
                {outcome(command)}
                {command.seconds !== null && ` · ${duration(command.seconds)}`}
              </p>
            </div>
            {command.results_file && link(command.results_file, "results", command.name, "Results")}
            {command.output_file && link(command.output_file, "report", command.name, "Download")}
          </li>
        ))}
      </ul>
    </Section>
  );
}

function Reports({ runId }: { runId: string }) {
  const { events } = useRunEvents(runId);
  const reports = useReports(runId, events.filter((event) => event.data.report).length);
  const newestFirst = Object.entries(reports.data ?? {}).reverse();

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
      {reports.data && newestFirst.length === 0 && (
        <p className="text-[13px] text-ink-muted">Nothing has been checked in this run yet.</p>
      )}
      {newestFirst.map(([file, result]) => (
        <Gate key={file} runId={runId} file={file} result={result} />
      ))}
    </div>
  );
}

export default function ReportsPage() {
  const { runId } = useParams<{ runId: string }>();
  return runId ? <Reports runId={runId} /> : <Navigate to="/" replace />;
}
