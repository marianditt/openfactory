import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import RunPage from "./RunPage";

/**
 * Run the caller's stubs, then render the run page at `route` with a fresh
 * query client. Returns what the setup returned.
 */
export function renderRunRoute<T>(setup: () => T, route = "/runs/run_1"): T {
  const prepared = setup();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[route]}>
        <Routes>
          <Route path="/runs/:runId" element={<RunPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return prepared;
}
