import { screen, within } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type * as Api from "../lib/api";
import type { GateRound, GateStep, RunEvent } from "../lib/types";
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

function aStep(overrides: Partial<GateStep> = {}): GateStep {
  return {
    name: "unit",
    command: "run-tests",
    passed: true,
    exit_code: 0,
    seconds: 309,
    findings: 0,
    output: "01-unit.log",
    lines: 10,
    tests: null,
    results: "",
    ...overrides,
  };
}

function aRound(overrides: Partial<GateRound> = {}): GateRound {
  return {
    id: "0001-tests",
    gate: "tests",
    passed: true,
    unavailable: false,
    finished_at: new Date().toISOString(),
    steps: [aStep()],
    ...overrides,
  };
}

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
  api.reports.mockResolvedValue([]);
  api.run.mockReturnValue(new Promise(() => {}));
  api.interrupts.mockResolvedValue([]);
  api.diff.mockResolvedValue({ diff: "", files: [] });
  api.canResumeVerification.mockResolvedValue({ eligible: false });
});

describe("the reports page", () => {
  it("lists the rounds newest first, each output with its own download", async () => {
    api.reports.mockResolvedValue([
      aRound({
        id: "0001-quality",
        gate: "quality",
        passed: false,
        steps: [
          aStep({ name: "test-files", output: "01-test-files.log", exit_code: null, seconds: null }),
          aStep({
            name: "source-files",
            output: "02-source-files.log",
            passed: false,
            exit_code: null,
            seconds: null,
            findings: 3,
          }),
        ],
      }),
      aRound({ id: "0002-tests" }),
    ]);
    open("/runs/run_1/reports");

    await screen.findByText("Source files");
    expect(screen.getAllByRole("heading", { level: 2 }).map((item) => item.textContent)).toEqual([
      "Tests",
      "Quality",
    ]);
    expect(screen.getByText("3 findings")).toBeTruthy();
    expect(screen.getByText("Passed · 5m 9s")).toBeTruthy();
    const download = screen.getByRole("link", { name: "Download Quality report: Source files" });
    expect(download.getAttribute("href")).toBe("/api/runs/run_1/reports/0001-quality/02-source-files.log");
  });

  it("tells a failure, a stopped step, and a gate that could not run apart", async () => {
    api.reports.mockResolvedValue([
      aRound({
        passed: false,
        steps: [
          aStep({ passed: false, exit_code: 2 }),
          aStep({ name: "slow", output: "02-slow.log", passed: false, exit_code: null, seconds: 3600 }),
        ],
      }),
      aRound({
        id: "0002-checks",
        gate: "checks",
        passed: false,
        unavailable: true,
        steps: [aStep({ name: "docker", passed: false, exit_code: null, seconds: null })],
      }),
    ]);
    open("/runs/run_1/reports");

    expect(await screen.findByText("Failed · 5m 9s")).toBeTruthy();
    expect(screen.getByText("Took too long · 1h 0m")).toBeTruthy();
    const checks = screen.getByRole("heading", { name: "Checks" }).closest("section")!;
    expect(within(checks).getByText("Could not run")).toBeTruthy();
  });

  it("counts the tests and offers their results", async () => {
    api.reports.mockResolvedValue([
      aRound({
        steps: [
          aStep({ tests: { total: 9, failed: 0, skipped: 2 }, results: "01-unit.xml" }),
          aStep({
            name: "e2e",
            output: "02-e2e.log",
            passed: false,
            exit_code: 1,
            tests: { total: 4, failed: 1, skipped: 0 },
          }),
        ],
      }),
    ]);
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
    api.reports.mockResolvedValue([aRound()]);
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
