import type { ReactElement } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import type { Account, PublicConfig } from "../lib/types";

/** The config of a factory that is set up, ready for per-test overrides. */
export function aConfig(overrides: Partial<PublicConfig> = {}): PublicConfig {
  return {
    version: "v1.2.14",
    repo_connector: "github",
    repo_default: "acme/widgets",
    github_configured: true,
    pr_review: true,
    attempts: 3,
    ready: true,
    missing: [],
    account_connected: true,
    repo_connected: true,
    agents: ["implementer"],
    quality: "balanced",
    ...overrides,
  };
}

export function anAccount(overrides: Partial<Account> = {}): Account {
  return {
    name: "first",
    label: "First AI",
    description: "A subscription.",
    login_methods: ["Subscription"],
    connected: true,
    usage: [],
    limited: [],
    ...overrides,
  };
}

/** Render with what every page has around it. */
export function renderApp(element: ReactElement, path = "/") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}>{element}</MemoryRouter>
    </QueryClientProvider>,
  );
}
