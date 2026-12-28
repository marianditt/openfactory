import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { IssueInfo } from "../lib/types";
import { aConfig, anAccount, renderApp } from "../test/data";
import { Composer } from "./Composer";

// The network is replaced at fetch, so the tests depend on the HTTP contract
// and not on the names of the client functions.

type Handler = () => Response | Promise<Response>;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const never = () => new Promise<Response>(() => {});

let listIssues: Handler;
let createRun: Handler;
let created: Record<string, unknown>[];

beforeEach(() => {
  window.localStorage?.clear();
  window.sessionStorage?.clear();
  created = [];
  listIssues = () => json([anIssue()]);
  createRun = () => json({ id: "run_new", status: "queued" }, 201);
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = input instanceof Request ? input : null;
    const target = input instanceof Request ? input.url : input instanceof URL ? input.href : input;
    const url = new URL(target, "http://localhost");
    const method = (init?.method ?? request?.method ?? "GET").toUpperCase();
    if (url.pathname === "/api/runs" && method === "POST") {
      const body = typeof init?.body === "string" ? init.body : ((await request?.text()) ?? "");
      created.push(JSON.parse(body) as Record<string, unknown>);
      return createRun();
    }
    if (url.pathname === "/api/issues") return listIssues();
    if (url.pathname === "/api/config") return json(aConfig());
    if (url.pathname === "/api/accounts") return json([anAccount()]);
    return json([]);
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function anIssue(number = 3, title = "Add pagination"): IssueInfo {
  return { number, title, url: `https://github.test/owner/name/issues/${number}`, labels: [] };
}

const PLAN = /^plan\b/i;
const IMPLEMENT = /^implement\b/i;
const WRITE = /^write a prompt/i;
const PICK = /pick a github issue/i;

function controls(name: RegExp): HTMLElement[] {
  return ["radio", "tab", "button", "link"].flatMap((role) => screen.queryAllByRole(role, { name }));
}

function control(name: RegExp): HTMLElement {
  const found = controls(name);
  expect(found).toHaveLength(1);
  return found[0];
}

function isSelected(element: HTMLElement): boolean {
  return (
    ["aria-checked", "aria-selected", "aria-pressed"].some((a) => element.getAttribute(a) === "true") ||
    (element instanceof HTMLInputElement && element.checked)
  );
}

const prompt = () => screen.getByRole<HTMLTextAreaElement>("textbox");
const type = (text: string) => fireEvent.change(prompt(), { target: { value: text } });
const startButton = () => screen.getByRole<HTMLButtonElement>("button", { name: /^start/i });
const isDisabled = (button: HTMLButtonElement) =>
  button.disabled || button.getAttribute("aria-disabled") === "true";

/** Lets queued requests run, so that "nothing was created" means something. */
const settle = () => act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));

async function renderComposer() {
  const onCreated = vi.fn();
  renderApp(<Composer onCreated={onCreated} />);
  await settle();
  return onCreated;
}

async function start() {
  await waitFor(() => expect(isDisabled(startButton())).toBe(false));
  fireEvent.click(startButton());
}

async function openPicker() {
  fireEvent.click(control(PICK));
  await settle();
}

describe("Composer modes", () => {
  it("shows Plan before Implement, with Implement selected", async () => {
    await renderComposer();

    const plan = control(PLAN);
    const implement = control(IMPLEMENT);
    expect(plan.compareDocumentPosition(implement) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(isSelected(implement)).toBe(true);
    expect(isSelected(plan)).toBe(false);
  });

  it("starts an implement run by default", async () => {
    const onCreated = await renderComposer();

    type("Add a health check");
    await start();

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(created).toHaveLength(1);
    expect(created[0]).toMatchObject({ task: "Add a health check", workflow: "implement" });
    expect(created[0].issue ?? null).toBeNull();
  });

  it("starts a plan run under Plan", async () => {
    const onCreated = await renderComposer();

    fireEvent.click(control(PLAN));
    type("A reporting feature");
    await start();

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(created).toHaveLength(1);
    expect(created[0]).toMatchObject({ task: "A reporting feature", workflow: "plan" });
    expect(created[0].issue ?? null).toBeNull();
  });

  it("sends the mode selected last after repeated switching", async () => {
    await renderComposer();
    type("Add a health check");

    for (let i = 0; i < 3; i += 1) {
      fireEvent.click(control(PLAN));
      fireEvent.click(control(IMPLEMENT));
    }
    expect(isSelected(control(IMPLEMENT))).toBe(true);
    expect(prompt().value).toBe("Add a health check");
    await start();

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0].workflow).toBe("implement");
  });

  it("keeps the typed text across mode switches", async () => {
    await renderComposer();
    type("Keep this draft");

    fireEvent.click(control(PLAN));
    expect(prompt().value).toBe("Keep this draft");
    fireEvent.click(control(IMPLEMENT));
    expect(prompt().value).toBe("Keep this draft");
  });
});

describe("Composer input", () => {
  it("shows the prompt by default under Implement", async () => {
    await renderComposer();

    expect(prompt()).toBeTruthy();
    expect(isSelected(control(WRITE))).toBe(true);
    expect(isSelected(control(PICK))).toBe(false);
    expect(screen.queryByText("Add pagination")).toBeNull();
  });

  it("has one issue control under Implement and none under Plan", async () => {
    await renderComposer();
    expect(controls(/issue/i)).toHaveLength(1);
    expect(control(PICK)).toBeTruthy();

    fireEvent.click(control(PLAN));

    expect(controls(/issue/i)).toHaveLength(0);
    expect(screen.queryByText(PICK)).toBeNull();
  });

  it("returns to the prompt, with its text, when Plan is chosen while picking", async () => {
    await renderComposer();
    type("Keep this draft");
    await openPicker();
    expect(await screen.findByText("Add pagination")).toBeTruthy();

    fireEvent.click(control(PLAN));

    expect(screen.queryByText("Add pagination")).toBeNull();
    expect(prompt().value).toBe("Keep this draft");
  });
});

describe("Composer issues", () => {
  it("lists the highest issue number first", async () => {
    listIssues = () =>
      json([anIssue(12, "Backlog item b"), anIssue(101, "Backlog item c"), anIssue(3, "Backlog item a")]);
    await renderComposer();
    await openPicker();

    const rows = await screen.findAllByRole("button", { name: /Backlog item/ });

    expect(rows.map((row) => row.textContent?.match(/#(\d+)/)?.[1])).toEqual(["101", "12", "3"]);
  });

  it("creates nothing when the confirmation is cancelled", async () => {
    const onCreated = await renderComposer();
    await openPicker();

    fireEvent.click(await screen.findByRole("button", { name: /Add pagination/ }));
    await settle();
    expect(created).toHaveLength(0);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await settle();

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(created).toHaveLength(0);
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("starts an implement run for the single issue once confirmed", async () => {
    const onCreated = await renderComposer();
    type("An unrelated draft");
    await openPicker();

    fireEvent.click(await screen.findByRole("button", { name: /Add pagination/ }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Start" }));

    await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
    expect(created).toHaveLength(1);
    expect(created[0]).toMatchObject({
      workflow: "implement",
      issue: "3",
      task: "Issue #3: Add pagination",
    });
  });

  it("indicates that issues are loading", async () => {
    listIssues = never;
    await renderComposer();
    await openPicker();

    expect(await screen.findByText("Loading open issues…")).toBeTruthy();
  });

  it("says when there are no open issues", async () => {
    listIssues = () => json([]);
    await renderComposer();
    await openPicker();

    expect(await screen.findByText("No open issues to pick.")).toBeTruthy();
  });
});

describe("Composer start action", () => {
  it("is disabled while the prompt is empty, and enabled by text", async () => {
    await renderComposer();
    expect(isDisabled(startButton())).toBe(true);

    type("x");
    await waitFor(() => expect(isDisabled(startButton())).toBe(false));

    type("");
    expect(isDisabled(startButton())).toBe(true);
  });

  it("does not submit an empty prompt from the keyboard", async () => {
    await renderComposer();

    fireEvent.keyDown(prompt(), { key: "Enter", ctrlKey: true });
    fireEvent.keyDown(prompt(), { key: "Enter", metaKey: true });
    await settle();

    expect(created).toHaveLength(0);
  });

  it.each([
    ["Ctrl", { ctrlKey: true }],
    ["Cmd", { metaKey: true }],
  ])("submits the prompt on %s+Enter", async (_label, modifier) => {
    await renderComposer();
    type("Add a health check");
    await waitFor(() => expect(isDisabled(startButton())).toBe(false));

    fireEvent.keyDown(prompt(), { key: "Enter", ...modifier });

    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({ task: "Add a health check", workflow: "implement" });
  });

  it("is blocked while a create is pending", async () => {
    createRun = never;
    await renderComposer();
    type("Add a health check");
    await start();

    await waitFor(() => expect(isDisabled(startButton())).toBe(true));
    fireEvent.keyDown(prompt(), { key: "Enter", ctrlKey: true });
    await settle();

    expect(created).toHaveLength(1);
  });

  it("shows why a create failed", async () => {
    createRun = () => json({ detail: "The repository is not reachable." }, 409);
    const onCreated = await renderComposer();
    type("Add a health check");
    await start();

    expect(await screen.findByText(/The repository is not reachable\./)).toBeTruthy();
    expect(onCreated).not.toHaveBeenCalled();
  });
});
