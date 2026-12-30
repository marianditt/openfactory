import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { RunEvent } from "../lib/types";
import { PhaseGraph } from "./PhaseGraph";
import { walkToCode } from "./phaseWalks.test-helper";
import { aRun } from "./runs.test-helper";

/** Each phase of a queued run's timeline, as "Name — state". */
function queuedPhases(events: RunEvent[]): string[] {
  render(<PhaseGraph events={events} run={aRun({ status: "queued" })} />);
  const list = screen.getByRole("list", { name: "Run phases" });
  const buttons = list.querySelectorAll("button[aria-controls]");
  return Array.from(buttons, (button) => button.getAttribute("aria-label") ?? "");
}

/** Prepare, Orchestrator, and Tester, each started and finished. */
function completedSteps(): RunEvent[] {
  return walkToCode<RunEvent>().slice(0, -1);
}

function stateOf(phases: string[], name: string): string {
  const label = phases.find((phase) => phase.startsWith(`${name} — `)) ?? "";
  return label.slice(name.length);
}

describe("PhaseGraph of a queued run", () => {
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });
  afterEach(cleanup);

  it("keeps the completed phases as done", () => {
    const phases = queuedPhases(completedSteps());

    for (const name of ["Prepare", "Orchestrator", "Tester"]) {
      expect(stateOf(phases, name)).toMatch(/^ — done/);
    }
  });

  it("shows no phase as running", () => {
    const phases = queuedPhases(completedSteps());

    expect(phases.length).toBeGreaterThan(0);
    expect(phases.filter((phase) => phase.includes(" — running"))).toEqual([]);
  });

  it("shows every phase as pending before any event", () => {
    const phases = queuedPhases([]);

    expect(phases.length).toBeGreaterThan(0);
    expect(phases.filter((phase) => !phase.includes(" — pending"))).toEqual([]);
  });

  it("shows a started, unfinished phase as neither done nor running", () => {
    // The walk ends with the implementer started and not finished.
    const state = stateOf(queuedPhases(walkToCode()), "Implementer");

    expect(state).toMatch(/^ — /);
    expect(state).not.toMatch(/^ — (done|running)/);
  });
});
