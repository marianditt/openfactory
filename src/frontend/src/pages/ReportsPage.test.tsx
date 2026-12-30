import { screen, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as Api from "../lib/api";
import type { Command, RunEvent, StepResult } from "../lib/types";
import { renderApp } from "../test/data";
import ReportsPage from "./ReportsPage";
import RunPage from "./RunPage";

const api = vi.hoisted(() => ({
  reports: vi.fn(),
  run: vi.fn(),
  interrupts: vi.fn(),
  diff: vi.fn(),
  canResumeVerification: vi.fn(),
}));
const stream = vi.hoisted(() => ({ events: [] as RunEvent[], connection: "live" }));
vi.mock("../lib/api", async (original) => ({ ...(await original<typeof Api>()), api }));
vi.mock("../hooks/useRunEvents", () => ({ useRunEvents: () => stream }));

function aCommand(overrides: Partial<Command> = {}): Command {
  return {
    name: "unit",
    command: "run-tests",
    exit_code: 0,
    seconds: 309,
    output_file: "01-unit.log",
    results_file: null,
    tests: null,
    ...overrides,
  };
}

function aResult(overrides: Partial<StepResult> = {}): StepResult {
  return {
    type: "result",
    step: 1,
    time: new Date().toISOString(),
    status: "ok",
    summary: ["All 1 command(s) succeeded"],
    problems: [],
    commands: [aCommand()],
    ...overrides,
  };
}

const TESTS = "0001-tests/out/result.json";

function open(path: string) {
  renderApp(
    <Routes>
      <Route path="/runs/:runId" element={<RunPage />} />
      <Route path="/runs/:runId/reports" element={<ReportsPage />} />
    </Routes>,
    path,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  api.reports.mockResolvedValue({});
  api.run.mockReturnValue(new Promise(() => {}));
  api.interrupts.mockResolvedValue([]);
  api.diff.mockResolvedValue({ diff: "", files: [] });
  api.canResumeVerification.mockResolvedValue({ eligible: false });
});

describe("the reports page", () => {
  it("lists the gates newest first, each output with its own download", async () => {
    api.reports.mockResolvedValue({
      "0001-quality/out/result.json": aResult({
        status: "failed",
        summary: ["3 finding(s) in 1 file(s)"],
        problems: [{ id: "1.1" }],
        commands: [],
      }),
      "0002-tests/out/result.json": aResult(),
    });
    open("/runs/run_1/reports");

    await screen.findByText("3 finding(s) in 1 file(s)");
    expect(screen.getAllByRole("heading", { level: 2 }).map((item) => item.textContent)).toEqual([
      "Tests",
      "Quality",
    ]);
    expect(screen.getByText("Passed · 5m 9s")).toBeTruthy();
    const href = (name: string) => screen.getByRole("link", { name }).getAttribute("href");
    expect(href("Download Quality report: Problems")).toBe("/api/runs/run_1/reports/0001-quality/result.json");
    expect(href("Download Tests report: unit")).toBe("/api/runs/run_1/reports/0002-tests/01-unit.log");
  });

  it("tells a failure, a stopped command, and a gate that could not run apart", async () => {
    api.reports.mockResolvedValue({
      [TESTS]: aResult({
        status: "failed",
        commands: [aCommand({ exit_code: 2 }), aCommand({ name: "slow", exit_code: null, seconds: 3600 })],
      }),
      "0002-checks/out/result.json": aResult({ status: "unavailable", summary: ["no daemon"], commands: [] }),
    });
    open("/runs/run_1/reports");

    expect(await screen.findByText("Failed · 5m 9s")).toBeTruthy();
    expect(screen.getByText("Took too long · 1h 0m")).toBeTruthy();
    const checks = screen.getByRole("heading", { name: "Checks" }).closest("section")!;
    expect(within(checks).getByText("Could not run")).toBeTruthy();
    expect(within(checks).getByText("no daemon")).toBeTruthy();
  });

  it("counts the tests and offers their results", async () => {
    api.reports.mockResolvedValue({
      [TESTS]: aResult({
        status: "failed",
        commands: [
          aCommand({ tests: { total: 9, failed: 0, skipped: 2 }, results_file: "01-unit.xml" }),
          aCommand({ name: "e2e", exit_code: 1, tests: { total: 4, failed: 1, skipped: 0 } }),
        ],
      }),
    });
    open("/runs/run_1/reports");

    expect(await screen.findByText("7 passed, 2 skipped · 5m 9s")).toBeTruthy();
    expect(screen.getByText("1 of 4 failed · 5m 9s")).toBeTruthy();
    const results = screen.getByRole("link", { name: "Download Tests results: unit" });
    expect(results.getAttribute("href")).toBe("/api/runs/run_1/reports/0001-tests/01-unit.xml");
    expect(screen.queryByRole("link", { name: "Download Tests results: e2e" })).toBeNull();
  });

  it("says when nothing has been checked", async () => {
    open("/runs/run_1/reports");
    expect(await screen.findByText("Nothing has been checked in this run yet.")).toBeTruthy();
  });
});

describe("the run page", () => {
  it("links to the reports once there are any", async () => {
    api.reports.mockResolvedValue({ [TESTS]: aResult() });
    open("/runs/run_1");
    const link = await screen.findByRole("link", { name: "Reports" });
    expect(link.getAttribute("href")).toBe("/runs/run_1/reports");
    expect(screen.queryByText("Download quality report")).toBeNull();
  });

  it("offers no reports before the first gate", async () => {
    open("/runs/run_1");
    await vi.waitFor(() => expect(api.reports).toHaveBeenCalled());
    expect(screen.queryByRole("link", { name: "Reports" })).toBeNull();
  });
});
