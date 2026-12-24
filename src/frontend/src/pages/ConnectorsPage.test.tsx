import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PublicConfig } from "../lib/types";
import ConnectorsPage from "./ConnectorsPage";

/** The full public config the cockpit serves, ready for per-test overrides. */
function aConfig(overrides: Partial<PublicConfig> = {}): PublicConfig {
  return {
    agent: "opencode",
    agent_runtime: "opencode",
    version: "v1.2.14",
    model: "claude-opus-5",
    sandbox_enabled: true,
    model_connector: "opencode-zen",
    model_requires_key: true,
    repo_connector: "github",
    repo_default: "acme/widgets",
    github_configured: true,
    pr_review: true,
    virtual_keys: true,
    attempts: 3,
    ready: false,
    missing: ["agent_runtime"],
    runtime_connected: false,
    repo_connected: true,
    agents: ["implementer", "planner", "orchestrator", "tester", "reviewer"],
    runtimes: [
      {
        name: "opencode",
        label: "OpenCode",
        description: "Sandboxed coding-agent runtime.",
        available: true,
        connected: false,
      },
    ],
    model_connectors: [
      { name: "opencode-zen", description: "OpenCode Console pay-as-you-go" },
      { name: "opencode-go", description: "OpenCode Go" },
    ],
    ...overrides,
  };
}

const api = vi.hoisted(() => ({
  config: vi.fn(),
  connectRuntime: vi.fn(),
  disconnectRuntime: vi.fn(),
  connectRepository: vi.fn(),
  disconnectRepository: vi.fn(),
  updateModelConnector: vi.fn(),
  repoChecks: vi.fn(),
  saveRepoChecks: vi.fn(),
  discoverRepoChecks: vi.fn(),
}));

vi.mock("../lib/api", () => ({ api }));

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ConnectorsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  api.repoChecks.mockResolvedValue({ checks: [], setup_command: "" });
});

describe("ConnectorsPage", () => {
  it("reports a disconnected factory and what is missing", async () => {
    api.config.mockResolvedValue(aConfig());
    renderPage();

    expect(await screen.findByText("disconnected")).toBeTruthy();
    // The repository requirement is satisfied, the runtime is not.
    expect(screen.getByText("Connect OpenCode with an API key")).toBeTruthy();
    expect(screen.getAllByText("acme/widgets").length).toBeGreaterThan(0);
  });

  it("lists every model connector and marks the active one", async () => {
    api.config.mockResolvedValue(aConfig());
    renderPage();

    expect(await screen.findByText("active")).toBeTruthy();
    // Every connector the backend offers is offered for switching.
    expect(screen.getAllByText("opencode-zen").length).toBeGreaterThan(0);
    expect(screen.getAllByText("opencode-go").length).toBeGreaterThan(0);
    // The inactive preset is switchable, the active one is not.
    expect(screen.getByRole("button", { name: "Use preset" })).toBeTruthy();
  });

  it("switches the model connector preset on request", async () => {
    api.config.mockResolvedValue(aConfig());
    api.updateModelConnector.mockResolvedValue({ ready: false, missing: [] });
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Use preset" }));

    await waitFor(() =>
      expect(api.updateModelConnector).toHaveBeenCalledWith("opencode-go"),
    );
  });

  it("surfaces a rejected preset switch instead of failing silently", async () => {
    api.config.mockResolvedValue(aConfig());
    api.updateModelConnector.mockRejectedValue(new Error("the connector is unreachable"));
    renderPage();

    fireEvent.click(await screen.findByRole("button", { name: "Use preset" }));

    expect(await screen.findByText("the connector is unreachable")).toBeTruthy();
  });

  it("asks for a runtime key before connecting the runtime", async () => {
    api.config.mockResolvedValue(aConfig());
    renderPage();

    const connect = await screen.findByRole("button", { name: "Verify & connect" });
    fireEvent.click(connect);

    expect(api.connectRuntime).not.toHaveBeenCalled();
  });

  it("shows the backend-unreachable state when the config fails", async () => {
    api.config.mockRejectedValue(new Error("network down"));
    renderPage();

    expect(await screen.findByText(/Backend unreachable/)).toBeTruthy();
  });
});
