import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { type Call, stubExceptions } from "../apiStub.test-helper";
import { QualityExceptionsCard } from "./QualityExceptionsCard";

const REPO = "owner/alpha";

const VENDORED = {
  id: "exc_1",
  scope: "path",
  path: "vendor/**",
  rule: null,
  reason: "Vendored code.",
  created_at: "2025-03-15T12:00:00Z",
  expires_on: "2031-11-23",
};

const GENERATED = {
  id: "exc_2",
  scope: "rule",
  path: "gen/**",
  rule: "duplication",
  reason: "Generated code.",
  created_at: "2025-03-15T12:00:00Z",
  expires_on: null,
};

function renderCard() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <QualityExceptionsCard repo={REPO} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function revokeButtons(): HTMLElement[] {
  return screen.queryAllByRole("button", { name: "Revoke exception" });
}

/** The largest block around a revoke button that holds no other one. */
function entryAround(button: HTMLElement): HTMLElement {
  let node = button;
  const alone = (element: HTMLElement) =>
    revokeButtons().filter((other) => element.contains(other)).length === 1;
  while (node.parentElement && alone(node.parentElement)) node = node.parentElement;
  return node;
}

function entryOf(reason: string): HTMLElement {
  const entry = revokeButtons()
    .map(entryAround)
    .find((element) => element.textContent?.includes(reason));
  if (!entry) throw new Error(`no listed exception with the reason ${reason}`);
  return entry;
}

function type(element: HTMLElement, value: string): void {
  fireEvent.change(element, { target: { value } });
}

function fill(path: string, reason: string, expires: string): void {
  type(screen.getByRole("textbox", { name: "Path pattern" }), path);
  type(screen.getByRole("textbox", { name: "Reason" }), reason);
  type(screen.getByLabelText("Expires after (optional)"), expires);
}

function add(): void {
  fireEvent.click(screen.getByRole("button", { name: "Add exception" }));
}

function sent(calls: Call[], method: string): Call[] {
  return calls.filter((call) => call.method === method);
}

/** Give a request or re-render that should not happen the chance to happen. */
function settle(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 20));
}

describe("QualityExceptionsCard", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("lists each exception of its repository with scope, reason, date and expiry", async () => {
    stubExceptions({
      [REPO]: [VENDORED, GENERATED],
      "owner/beta": [{ ...VENDORED, id: "exc_beta", reason: "Belongs to beta." }],
    });
    renderCard();
    await screen.findByText(/Vendored code\./);

    expect(revokeButtons()).toHaveLength(2);
    expect(document.body.textContent).not.toContain("Belongs to beta.");
    const vendored = entryOf("Vendored code.").textContent;
    expect(vendored).toMatch(/vendor\/\*\*|path/i);
    expect(vendored).toMatch(/2025|Mar|ago/);
    expect(vendored).toMatch(/2031/);
    expect(vendored).toMatch(/23/);
    expect(entryOf("Generated code.").textContent).toMatch(/gen\/\*\*|rule/i);
  });

  it("shows no exceptions for an empty list", async () => {
    const calls = stubExceptions();
    renderCard();
    await waitFor(() => expect(sent(calls, "GET")).not.toHaveLength(0));
    await settle();

    expect(screen.getByRole("combobox", { name: "Rule" })).toBeTruthy();
    expect(revokeButtons()).toEqual([]);
  });

  it("adds an exception with a reason and an expiry, then lists it", async () => {
    const calls = stubExceptions({ [REPO]: [GENERATED] });
    renderCard();
    await screen.findByText(/Generated code\./);

    fill("third_party/**", "Not ours.", "2031-11-23");
    add();

    await screen.findByText(/Not ours\./);
    expect(sent(calls, "POST")).toHaveLength(1);
    expect(sent(calls, "POST")[0]).toMatchObject({
      repo: REPO,
      body: { path: "third_party/**", reason: "Not ours.", expires_on: "2031-11-23" },
    });
    expect(entryOf("Not ours.").textContent).toMatch(/2031/);
    expect(entryOf("Not ours.").textContent).toMatch(/23/);
  });

  it("adds an exception without an expiry", async () => {
    const calls = stubExceptions();
    renderCard();

    fill("third_party/**", "Not ours.", "");
    add();

    await screen.findByText(/Not ours\./);
    const body = sent(calls, "POST")[0].body as { expires_on?: string | null };
    expect(body.expires_on ?? null).toBeNull();
  });

  it.each(["", "   "])("does not accept an add with the reason %j", async (reason) => {
    const calls = stubExceptions();
    renderCard();

    fill("third_party/**", reason, "");
    add();
    await settle();

    expect(screen.getByRole("textbox", { name: "Reason" }).hasAttribute("required")).toBe(true);
    expect(sent(calls, "POST")).toEqual([]);
    expect(revokeButtons()).toEqual([]);
  });

  it("removes only the revoked exception from the list", async () => {
    vi.stubGlobal("confirm", () => true);
    const calls = stubExceptions({ [REPO]: [VENDORED, GENERATED] });
    renderCard();
    await screen.findByText(/Vendored code\./);

    const button = revokeButtons().find((each) => entryOf("Vendored code.").contains(each));
    fireEvent.click(button!);

    await waitFor(() => expect(screen.queryByText(/Vendored code\./)).toBeNull());
    expect(screen.getByText(/Generated code\./)).toBeTruthy();
    expect(sent(calls, "DELETE")).toMatchObject([
      { path: "/api/quality-exceptions/exc_1", repo: REPO },
    ]);
  });
});
