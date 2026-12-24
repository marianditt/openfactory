import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { PublicConfig } from "../lib/types";
import { TopBar } from "./TopBar";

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
    ready: true,
    missing: [],
    runtime_connected: true,
    repo_connected: true,
    agents: ["implementer"],
    runtimes: [],
    model_connectors: [],
    ...overrides,
  };
}

describe("TopBar", () => {
  it("shows the running factory version", () => {
    render(
      <MemoryRouter>
        <TopBar config={aConfig()} />
      </MemoryRouter>,
    );

    expect(screen.getByText("v1.2.14")).toBeTruthy();
  });

  it("hides the version badge when the backend served none", () => {
    render(
      <MemoryRouter>
        <TopBar config={aConfig({ version: "" })} />
      </MemoryRouter>,
    );

    expect(screen.queryByText(/^v\d/)).toBeNull();
  });

  it("links an unactivated factory to the connector settings", () => {
    render(
      <MemoryRouter>
        <TopBar config={aConfig({ ready: false })} />
      </MemoryRouter>,
    );

    const link = screen.getByRole("link", { name: /not activated/ });
    expect(link.getAttribute("href")).toBe("/settings/connectors");
  });

  it("names the sandboxed runtime when the factory is ready", () => {
    render(
      <MemoryRouter>
        <TopBar config={aConfig()} />
      </MemoryRouter>,
    );

    expect(screen.getByText("sandboxed opencode")).toBeTruthy();
  });
});
