import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { Step } from "../lib/types";
import { PhaseGraph } from "./PhaseGraph";
import { aRun } from "./runs.test-helper";
import { aStep } from "./steps/steps.test-helper";

/** Each phase of a queued run's timeline, as "Name — state". */
function queuedPhases(steps: Step[]): string[] {
  render(<PhaseGraph steps={steps} run={aRun({ status: "queued" })} />);
  const list = screen.getByRole("list", { name: "Run phases" });
  const buttons = list.querySelectorAll("button[aria-controls]");
  return Array.from(buttons, (button) => button.getAttribute("aria-label") ?? "");
}

const COMPLETED = [aStep(0, "human"), aStep(1, "prepare"), aStep(2, "orchestrator"), aStep(3, "tester")];
const INTERRUPTED = aStep(4, "implementer", { status: "running", ended_at: null });

describe("PhaseGraph of a queued run", () => {
  beforeAll(() => {
    Element.prototype.scrollIntoView = vi.fn();
  });
  afterEach(cleanup);

  it("keeps the completed phases as done and shows none as running", () => {
    const phases = queuedPhases([...COMPLETED, INTERRUPTED]);

    for (const name of ["Prepare", "Orchestrator", "Tester"]) {
      expect(phases).toContain(`${name} — done`);
    }
    // Started and not finished: neither done nor running.
    expect(phases).toContain("Implementer — queued");
    expect(phases.filter((phase) => phase.includes(" — running"))).toEqual([]);
  });

  it("shows every phase as pending before the first step", () => {
    const phases = queuedPhases(COMPLETED.slice(0, 1));

    expect(phases.length).toBeGreaterThan(0);
    expect(phases.filter((phase) => !phase.includes(" — pending"))).toEqual([]);
  });
});
