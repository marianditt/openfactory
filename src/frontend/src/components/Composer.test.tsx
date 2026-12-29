import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { aConfig, anAccount, renderApp } from "../test/data";
import { Composer } from "./Composer";

function json(body: unknown, status = 200): Promise<Response> {
  const headers = { "Content-Type": "application/json" };
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers }));
}

function never(): Promise<Response> {
  return new Promise<Response>(() => {});
}

function anIssue(number: number, title: string) {
  const url = `https://github.test/owner/name/issues/${number}`;
  return { number, title, url, labels: ["feature"] };
}

function createdRun(): Promise<Response> {
  return json({ id: "run_1", status: "queued" });
}

function openIssues(): Promise<Response> {
  return json([anIssue(3, "Add pagination")]);
}

/** What the stubbed backend answers, and the runs it was asked to create. */
const network = {
  created: [] as Record<string, unknown>[],
  createRun: createdRun,
  listIssues: openIssues,
};

function answerGet(path: string): Promise<Response> {
  if (path === "/api/issues") return network.listIssues();
  if (path === "/api/config") return json(aConfig());
  if (path === "/api/accounts") return json([anAccount()]);
  return json([]);
}

function urlOf(input: RequestInfo | URL): string {
  if (typeof input === "string") return input;
  return input instanceof URL ? input.href : input.url;
}

function fakeFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const path = new URL(urlOf(input), "http://localhost").pathname;
  if (path === "/api/runs" && init?.method === "POST") {
    const body: BodyInit | null | undefined = init.body;
    if (typeof body === "string") {
      network.created.push(JSON.parse(body) as Record<string, unknown>);
    }
    return network.createRun();
  }
  return answerGet(path);
}

function stubNetwork() {
  Object.assign(network, { created: [], createRun: createdRun, listIssues: openIssues });
  vi.stubGlobal("fetch", fakeFetch);
}

function resetBrowser() {
  window.localStorage?.clear();
  window.sessionStorage?.clear();
  stubNetwork();
}

function restoreGlobals() {
  vi.unstubAllGlobals();
}

beforeEach(resetBrowser);
afterEach(restoreGlobals);

const PLAN = /^plan\b/i;
const IMPLEMENT = /^implement\b/i;
const WRITE = /^write a prompt/i;
const PICK = /pick a github issue/i;

function controls(name: RegExp): HTMLElement[] {
  return ["radio", "tab", "button", "link"].flatMap((role) => {
    return screen.queryAllByRole(role, { name });
  });
}

function control(name: RegExp): HTMLElement {
  const found = controls(name);
  expect(found).toHaveLength(1);
  return found[0];
}

function isSelected(element: HTMLElement): boolean {
  return (
    ["aria-checked", "aria-selected", "aria-pressed"].some((a) => {
      return element.getAttribute(a) === "true";
    }) ||
    (element instanceof HTMLInputElement && element.checked)
  );
}

function prompt(): HTMLTextAreaElement {
  return screen.getByRole<HTMLTextAreaElement>("textbox");
}

function type(text: string) {
  fireEvent.change(prompt(), { target: { value: text } });
}

function startButton(): HTMLButtonElement {
  return screen.getByRole<HTMLButtonElement>("button", { name: /^start/i });
}

function isDisabled(button: HTMLButtonElement): boolean {
  return button.disabled || button.getAttribute("aria-disabled") === "true";
}

/** Lets queued requests run, so that "nothing was created" means something. */
function settle() {
  return act(() => new Promise<void>((resolve) => setTimeout(resolve, 0)));
}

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

/** Waits for exactly one created run and returns its request body. */
async function theCreatedRun(onCreated: ReturnType<typeof vi.fn>) {
  await waitFor(() => expect(onCreated).toHaveBeenCalledTimes(1));
  expect(network.created).toHaveLength(1);
  return network.created[0];
}

async function openPicker() {
  fireEvent.click(control(PICK));
  await settle();
}

function modeSelectionTests() {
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

    const run = await theCreatedRun(onCreated);
    expect(run).toMatchObject({ task: "Add a health check", workflow: "implement" });
    expect(run.issue ?? null).toBeNull();
  });

  it("starts a plan run under Plan", async () => {
    const onCreated = await renderComposer();

    fireEvent.click(control(PLAN));
    type("A reporting feature");
    await start();

    const run = await theCreatedRun(onCreated);
    expect(run).toMatchObject({ task: "A reporting feature", workflow: "plan" });
    expect(run.issue ?? null).toBeNull();
  });

}

function modeSwitchingTests() {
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

    await waitFor(() => expect(network.created).toHaveLength(1));
    expect(network.created[0].workflow).toBe("implement");
  });

  it("keeps the typed text across mode switches", async () => {
    await renderComposer();
    type("Keep this draft");

    fireEvent.click(control(PLAN));
    expect(prompt().value).toBe("Keep this draft");
    fireEvent.click(control(IMPLEMENT));
    expect(prompt().value).toBe("Keep this draft");
  });
}

function inputTests() {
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
}

function issueConfirmationTests() {
  it("creates nothing when the confirmation is cancelled", async () => {
    const onCreated = await renderComposer();
    await openPicker();

    fireEvent.click(await screen.findByRole("button", { name: /Add pagination/ }));
    await settle();
    expect(network.created).toHaveLength(0);
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    await settle();

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(network.created).toHaveLength(0);
    expect(onCreated).not.toHaveBeenCalled();
  });

  it("starts an implement run for the single issue once confirmed", async () => {
    const onCreated = await renderComposer();
    type("An unrelated draft");
    await openPicker();

    fireEvent.click(await screen.findByRole("button", { name: /Add pagination/ }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Start" }));

    expect(await theCreatedRun(onCreated)).toMatchObject({
      workflow: "implement",
      issue: "3",
      task: "Issue #3: Add pagination",
    });
  });
}

async function renderIssuePicker() {
  await renderComposer();
  await openPicker();
}

function issueNumber(row: HTMLElement) {
  return row.textContent?.match(/#(\d+)/)?.[1];
}

function issueOrderTests() {
  it("lists the highest issue number first", async () => {
    network.listIssues = () =>
      json([anIssue(12, "Backlog item b"), anIssue(101, "Backlog item c"), anIssue(3, "Backlog item a")]);
    await renderIssuePicker();

    const rows = await screen.findAllByRole("button", { name: /Backlog item/ });

    expect(rows.map(issueNumber)).toEqual(["101", "12", "3"]);
  });
}

function issueListStatusTests() {
  it("indicates that issues are loading", async () => {
    network.listIssues = never;
    await renderIssuePicker();

    expect(await screen.findByText("Loading open issues…")).toBeTruthy();
  });

  it("says when there are no open issues", async () => {
    network.listIssues = () => json([]);
    await renderIssuePicker();

    expect(await screen.findByText("No open issues to pick.")).toBeTruthy();
  });
}

function startAvailabilityTests() {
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

    expect(network.created).toHaveLength(0);
  });

  it.each([
    ["Ctrl", { ctrlKey: true }],
    ["Cmd", { metaKey: true }],
  ])("submits the prompt on %s+Enter", async (_label, modifier) => {
    await renderComposer();
    type("Add a health check");
    await waitFor(() => expect(isDisabled(startButton())).toBe(false));

    fireEvent.keyDown(prompt(), { key: "Enter", ...modifier });

    await waitFor(() => expect(network.created).toHaveLength(1));
    expect(network.created[0]).toMatchObject({ task: "Add a health check", workflow: "implement" });
  });

}

function createRequestTests() {
  it("is blocked while a create is pending", async () => {
    network.createRun = never;
    await renderComposer();
    type("Add a health check");
    await start();

    await waitFor(() => expect(isDisabled(startButton())).toBe(true));
    fireEvent.keyDown(prompt(), { key: "Enter", ctrlKey: true });
    await settle();

    expect(network.created).toHaveLength(1);
  });

  it("shows why a create failed", async () => {
    network.createRun = () => json({ detail: "The repository is not reachable." }, 409);
    const onCreated = await renderComposer();
    type("Add a health check");
    await start();

    expect(await screen.findByText(/The repository is not reachable\./)).toBeTruthy();
    expect(onCreated).not.toHaveBeenCalled();
  });
}

function modeSuite() {
  modeSelectionTests();
  modeSwitchingTests();
}

function issueSuite() {
  issueOrderTests();
  issueListStatusTests();
  issueConfirmationTests();
}

function startActionSuite() {
  startAvailabilityTests();
  createRequestTests();
}

describe("Composer modes", modeSuite);
describe("Composer input", inputTests);
describe("Composer issues", issueSuite);
describe("Composer start action", startActionSuite);
