import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderRunRoute } from "../../pages/renderRunPage.test-helper";
import { FedStream } from "../fedStream.test-helper";
import { anEvent, type TestRun } from "../runs.test-helper";
import type { RunEvent } from "../../lib/types";
import { aStep, anAttempt, did, stubSteps, type Recorded } from "./steps.test-helper";

function renderSteps(recorded: Partial<Recorded>, run: Partial<TestRun> = {}) {
  const all: Recorded = { steps: [], activity: {}, files: {}, ...recorded };
  renderRunRoute(() => stubSteps(all, run));
  return all;
}

function timeline(): HTMLElement {
  return screen.getByRole("region", { name: "Steps" });
}

/** The header of a step, by its number. */
async function header(number: number | "run"): Promise<HTMLElement> {
  return await waitFor(() => {
    const button = timeline().querySelector<HTMLElement>(`[data-step="${number}"] > button`);
    if (!button) throw new Error(`step ${number} is not listed`);
    return button;
  });
}

function openSteps(): (string | null)[] {
  const headers = timeline().querySelectorAll('[data-step] > button[aria-expanded="true"]');
  return [...headers].map((button) => button.parentElement!.getAttribute("data-step"));
}

function send(type: string, data: unknown): void {
  act(() => FedStream.opened.forEach((stream) => stream.send(type, data)));
}

function part(name: string): HTMLElement {
  return screen.getByRole("region", { name });
}

afterEach(() => vi.unstubAllGlobals());

describe("the timeline of a run's steps", () => {
  it("lists every visit in order with its state and duration, and opens the newest", async () => {
    renderSteps({
      steps: [
        aStep(1, "tests", { outcome: "failed" }),
        aStep(2, "tester"),
        aStep(3, "tests", { status: "running", ended_at: null }),
      ],
    });
    await waitFor(() => expect(openSteps()).toEqual(["3"]));
    const listed = [...timeline().querySelectorAll("[data-step] > button")].map((b) => b.textContent);
    expect(listed[0]).toBe("1Testsfound problems1m 5s");
    expect(listed[1]).toBe("2Testerdone1m 5s");
    expect(listed[2]).toContain("3Testsrunning");
  });

  it("follows the newest step until the reader opens one, and again on request", async () => {
    const all = renderSteps({ steps: [aStep(1, "prepare"), aStep(2, "tester")] });
    await waitFor(() => expect(openSteps()).toEqual(["2"]));
    fireEvent.click(await header(1));
    expect(openSteps()).toEqual(["1"]);

    all.steps = [...all.steps, aStep(3, "implementer")];
    send("step", { step: 3, activity: false });
    await header(3);
    expect(openSteps()).toEqual(["1"]);

    fireEvent.click(within(timeline()).getByRole("button", { name: "Jump to current" }));
    expect(openSteps()).toEqual(["3"]);
    all.steps = [...all.steps, aStep(4, "commit")];
    send("step", { step: 4, activity: false });
    await waitFor(() => expect(openSteps()).toEqual(["4"]));
  });

  it("keeps the open step when the reader scrolls", async () => {
    const all = renderSteps({ steps: [aStep(1, "prepare")] });
    await waitFor(() => expect(openSteps()).toEqual(["1"]));
    fireEvent.wheel(window);
    all.steps = [...all.steps, aStep(2, "tester")];
    send("step", { step: 2, activity: false });
    await header(2);
    expect(openSteps()).toEqual(["1"]);
  });

  it("shows live activity once each, also after the connection was lost", async () => {
    const running = aStep(1, "prepare", { status: "running", ended_at: null });
    const all = renderSteps({ steps: [running], activity: { 1: [did("action", "First")] } });
    await screen.findByText("First");

    all.activity[1].push(did("action", "Second"));
    send("step", { step: 1, activity: true });
    send("step", { step: 1, activity: true });
    await screen.findByText("Second");

    // Added while nothing could be heard; the connection comes back.
    all.activity[1].push(did("action", "Third"));
    act(() => FedStream.opened.forEach((stream) => stream.onopen?.()));
    await screen.findByText("Third");
    for (const text of ["First", "Second", "Third"]) expect(screen.getAllByText(text)).toHaveLength(1);
  });

  it("moves the overview with the steps, also after the connection was lost", async () => {
    const all = renderSteps({ steps: [aStep(1, "prepare")] });
    await screen.findByRole("button", { name: "Prepare — done" });

    all.steps = [...all.steps, aStep(2, "orchestrator", { status: "running", ended_at: null })];
    act(() => FedStream.opened.forEach((stream) => stream.onopen?.()));
    await screen.findByRole("button", { name: "Orchestrator — running" });
  });

  it("shows each attempt within its step, and a tool's result with its call", async () => {
    renderSteps({
      steps: [aStep(1, "tester", { attempts: [anAttempt("limit", "opus"), anAttempt("ok", "sonnet")] })],
      activity: {
        1: [
          did("thought", "Look first", { attempt: 1 }),
          did("tool_call", "", { attempt: 2, call: "c", tool: "read", input: { path: "/workspace/a.py" } }),
          did("tool_result", "x = 1", { attempt: 2, call: "c" }),
        ],
      },
    });
    expect(await screen.findByText("Attempt 1 · claude-code · opus · usage limit reached")).toBeTruthy();
    expect(screen.getByText("Attempt 2 · claude-code · sonnet · done")).toBeTruthy();
    expect((await header(1)).textContent).toContain("2 attempts");
    expect(screen.queryByText("x = 1")).toBeNull();
    fireEvent.click(await screen.findByRole("button", { name: "read a.py" }));
    expect(screen.getByText("x = 1")).toBeTruthy();
  });

  it("shows what belongs to no step in an entry of its own", async () => {
    renderSteps({ steps: [aStep(1, "prepare")] });
    await header(1);
    send("log", anEvent<RunEvent>("log", "Cancellation requested; stopping run"));
    fireEvent.click(await header("run"));
    expect(openSteps()).toEqual(["run"]);
    const shown = timeline().querySelector('[data-step="run"]')!.textContent;
    expect(shown).toContain("Cancellation requested; stopping run");
  });

  it.each([
    ["succeeded", "Not recorded"],
    ["queued", "The first step has not started yet."],
  ] as const)("explains a %s run without steps", async (status, text) => {
    renderSteps({}, { status });
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    // The overview of a run that will never have steps would be empty.
    expect(screen.queryByRole("list", { name: "Run phases" }) !== null).toBe(status === "queued");
  });
});

const TASK = "0001-orchestrator/out/task.json";
const RESULT = "0002-tester/out/result.json";

function message(type: string, from: string, fields: object): string {
  return JSON.stringify({ type, step: 1, from, time: "2026-01-01T12:00:00Z", ...fields });
}

function aRelay(activity: Recorded["activity"] = {}): Partial<Recorded> {
  return {
    steps: [
      aStep(1, "orchestrator", { files: [TASK] }),
      aStep(2, "tester", { received: [TASK], files: [RESULT], attempts: [anAttempt("ok")] }),
      aStep(3, "orchestrator", { received: [RESULT] }),
    ],
    activity,
    files: {
      [TASK]: message("task", "orchestrator", { to: "tester", goal: "Prove it", context: [], requirements: [["It *works*"]] }),
      [RESULT]: message("result", "tester", { status: "ok", summary: ["Wrote 2 tests"], problems: [], commands: [] }),
    },
  };
}

describe("the files of a step", () => {
  it("links input to the step that wrote it and output to the step that got it", async () => {
    renderSteps(aRelay());
    fireEvent.click(await header(2));
    expect(await within(part("Output")).findByText("Wrote 2 tests")).toBeTruthy();
    fireEvent.click(within(part("Input")).getByRole("button", { name: "task.json" }));
    expect(await within(part("Input")).findByText("Prove it")).toBeTruthy();
    // Labelled fields; an empty one is left out.
    expect(within(part("Input")).getByText("Requirements")).toBeTruthy();
    expect(within(part("Input")).queryByText("Context")).toBeNull();

    fireEvent.click(within(part("Output")).getByRole("button", { name: "to step 3 · Orchestrator" }));
    expect(openSteps()).toEqual(["3"]);
    fireEvent.click(within(part("Input")).getByRole("button", { name: "from step 2 · Tester" }));
    expect(openSteps()).toEqual(["2"]);
  });

  it.each([
    ["an unread file", [], true],
    ["a file that only the inbox names", [did("tool_result", `Read ${TASK}`, { attempt: 1 })], true],
    ["a searched folder", [did("tool_call", "", { attempt: 1, tool: "grep", input: { pattern: "x", path: "/workspace/x/0001-orchestrator/out" } })], false],
    ["a read file", [did("tool_call", "", { attempt: 1, tool: "read", input: { path: `/workspace/x/${TASK}` } })], false],
  ])("marks %s of a finished agent", async (_, entries, marked) => {
    renderSteps(aRelay({ 2: entries }));
    fireEvent.click(await header(2));
    await within(part("Output")).findByText("Wrote 2 tests");
    expect(within(part("Input")).queryByText("possibly not read") !== null).toBe(marked);
    // The third step has no agent's attempts, so nothing is said about it.
    fireEvent.click(await header(3));
    expect(screen.queryByText("possibly not read")).toBeNull();
  });

  it("shows a failed check's tests and its complete output", async () => {
    const out = "0001-tests/out";
    const command = {
      name: "unit", command: "pytest", exit_code: 1, seconds: 4, output_file: "01-unit.log",
      results_file: "01-unit.xml", tests: { total: 3, failed: 1, skipped: 0 },
    };
    renderSteps({
      steps: [aStep(1, "tests", { outcome: "failed", files: [`${out}/01-unit.log`, `${out}/01-unit.xml`, `${out}/result.json`] })],
      files: {
        [`${out}/result.json`]: message("result", "factory", { status: "failed", summary: [], problems: [], commands: [command] }),
        [`${out}/01-unit.xml`]:
          '<testsuites><testsuite><testcase classname="cart" name="adds"/><testcase classname="cart" name="removes"><failure message="1 is not 0">at line 9</failure></testcase></testsuite></testsuites>',
        [`${out}/01-unit.log`]: "every *line*",
      },
    });
    expect(await screen.findByText("1 of 3 failed · 4s")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "01-unit.xml" }));
    expect(await screen.findByText("cart › removes")).toBeTruthy();
    expect(screen.getByText("1 is not 0")).toBeTruthy();
    expect(screen.queryByText("cart › adds")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "01-unit.log" }));
    expect(await screen.findByText("every *line*")).toBeTruthy();
  });

  it.each([
    ["result.json", '{"type": "result"'],
    ["result.json", '{"type": "result", "from": "tester"}'],
    ["01-unit.xml", "<testsuite"],
    ["notes.bin", "anything"],
  ])("shows an invalid or unknown %s as plain text", async (name, text) => {
    const file = `0001-tests/out/${name}`;
    renderSteps({ steps: [aStep(1, "tests", { files: [file] })], files: { [file]: text } });
    const row = await screen.findByRole("button", { name });
    if (row.getAttribute("aria-expanded") === "false") fireEvent.click(row);
    expect(await screen.findByText(text)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows what a step changed in its agent's memory", async () => {
    const memory = (step: number) => `000${step}-tester/memory.md`;
    renderSteps({
      steps: [1, 2, 3].map((step) => aStep(step, "tester", { files: [memory(step)] })),
      files: { [memory(1)]: "# Notes\nold\nkept", [memory(2)]: "# Notes\nkept\nnew", [memory(3)]: "# Notes\nkept\nnew" },
    });
    expect(await screen.findByText("Unchanged in this step.")).toBeTruthy();
    fireEvent.click(await header(2));
    const changes = await screen.findByRole("list", { name: "Changes to the memory" });
    const lines = within(changes).getAllByRole("listitem").map((line) => line.getAttribute("aria-label"));
    expect(lines).toEqual(["removed: old", "added: new"]);
    fireEvent.click(await header(1));
    expect(await screen.findByRole("heading", { name: "Notes" })).toBeTruthy();
  });

  it("says when a section has no content", async () => {
    renderSteps({ steps: [aStep(1, "prepare")] });
    expect(await screen.findByText("Nothing was recorded.")).toBeTruthy();
    for (const text of ["It was given no files.", "It left no files.", "It has no memory."]) {
      expect(screen.getByText(text)).toBeTruthy();
    }
  });
});
