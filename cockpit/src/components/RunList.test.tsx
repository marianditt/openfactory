import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Run } from "../lib/types";
import { RunList } from "./RunList";

/** A run with everything the list renders, ready for per-test overrides. */
function aRun(overrides: Partial<Run> = {}): Run {
  const now = new Date().toISOString();
  return {
    id: "run_1",
    status: "succeeded",
    task: "Add a health check",
    workflow: "implement",
    repo: "owner/repo",
    issue: null,
    issue_links: [],
    branch: null,
    commit_sha: null,
    base_sha: null,
    plan: null,
    summary: null,
    error: null,
    pr_url: null,
    pr_number: null,
    pr_state: null,
    merged_sha: null,
    awaiting_interrupt_id: null,
    cancel_requested: false,
    created_at: now,
    updated_at: now,
    started_at: now,
    finished_at: now,
    ...overrides,
  };
}

/** Every filter's population, one run per status class. */
function theRuns(): Run[] {
  return [
    aRun({ id: "run_queued", status: "queued", task: "Queue the nightly build" }),
    aRun({ id: "run_running", status: "running", task: "Refactor the store" }),
    aRun({ id: "run_attention", status: "needs_input", task: "Pick the report format" }),
    aRun({ id: "run_failed", status: "failed", task: "Fix the flaky gate" }),
    aRun({ id: "run_done", status: "succeeded", task: "Ship the release notes" }),
  ];
}

function renderList(runs: Run[], onSelect: (id: string) => void = vi.fn()) {
  return render(<RunList runs={runs} selectedId={null} onSelect={onSelect} />);
}

describe("RunList", () => {
  it("shows every run and the total count", () => {
    renderList(theRuns());

    for (const task of [
      "Queue the nightly build",
      "Refactor the store",
      "Pick the report format",
      "Fix the flaky gate",
      "Ship the release notes",
    ]) {
      expect(screen.getByText(task)).toBeTruthy();
    }
    expect(screen.getByText("5")).toBeTruthy();
  });

  it("keeps only queued and running runs under the Active filter", () => {
    renderList(theRuns());

    fireEvent.click(screen.getByRole("button", { name: "Active" }));

    expect(screen.getByText("Queue the nightly build")).toBeTruthy();
    expect(screen.getByText("Refactor the store")).toBeTruthy();
    expect(screen.queryByText("Pick the report format")).toBeNull();
    expect(screen.queryByText("Fix the flaky gate")).toBeNull();
    expect(screen.queryByText("Ship the release notes")).toBeNull();
  });

  it("keeps only runs needing input or failed under the Attention filter", () => {
    renderList(theRuns());

    fireEvent.click(screen.getByRole("button", { name: "Attention" }));

    expect(screen.getByText("Pick the report format")).toBeTruthy();
    expect(screen.getByText("Fix the flaky gate")).toBeTruthy();
    // a question waiting on the user is flagged as such
    expect(screen.getByText("needs you")).toBeTruthy();
    expect(screen.queryByText("Queue the nightly build")).toBeNull();
    expect(screen.queryByText("Refactor the store")).toBeNull();
    expect(screen.queryByText("Ship the release notes")).toBeNull();
  });

  it("reports the run the user selects", () => {
    const onSelect = vi.fn();
    renderList(theRuns(), onSelect);

    fireEvent.click(screen.getByRole("button", { name: /Fix the flaky gate/ }));

    expect(onSelect).toHaveBeenCalledWith("run_failed");
  });

  it("flags a run whose cancellation was requested", () => {
    renderList([aRun({ status: "running", cancel_requested: true })]);

    expect(screen.getByText("cancelling")).toBeTruthy();
  });

  it("invites the first dispatch when there are no runs", () => {
    renderList([]);

    expect(screen.getByText("Dispatch your first run to begin.")).toBeTruthy();
  });

  it("says when a filter has nothing to show", () => {
    renderList([
      aRun({ id: "run_done", status: "succeeded", task: "Ship the release notes" }),
    ]);

    fireEvent.click(screen.getByRole("button", { name: "Active" }));

    expect(screen.getByText("Nothing in this filter.")).toBeTruthy();
  });
});
