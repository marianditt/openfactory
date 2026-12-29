import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubRun } from "../components/apiStub.test-helper";
import { aRun } from "../components/runs.test-helper";
import RunPage from "./RunPage";

function renderRun(excepted: number | undefined) {
  const calls = stubRun(aRun({ status: "succeeded", excepted_findings: excepted }));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/runs/run_1"]}>
        <Routes>
          <Route path="/runs/:runId" element={<RunPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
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
