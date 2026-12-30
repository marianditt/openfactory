import { cleanup, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubRun } from "../components/apiStub.test-helper";
import { aRun } from "../components/runs.test-helper";
import { renderRunRoute } from "./renderRunPage.test-helper";

function renderRun(excepted: number | undefined) {
  return renderRunRoute(() =>
    stubRun(aRun({ status: "succeeded", excepted_findings: excepted })),
  );
}

describe("RunPage excepted findings", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it.each([
    [3, 3],
    [undefined, 0],
  ])("reports a run with excepted_findings %s as %i", async (excepted, shown) => {
    const calls = renderRun(excepted);

    // First the page has to ask for its run, then show what came back.
    await waitFor(() => expect(calls.map((call) => call.path)).toContain("/api/runs/run_1"));
    await waitFor(() =>
      expect(document.body.textContent).toMatch(
        new RegExp(`Excepted quality findings: ${shown}(?!\\d)`),
      ),
    );
  });
});
