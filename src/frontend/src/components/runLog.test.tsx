import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ComponentType } from "react";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import type { ConnectionState } from "../hooks/useRunEvents";
import type { RunEvent } from "../lib/types";

// The two forms of Vite's glob import that this suite uses.
declare global {
  interface ImportMeta {
    glob(
      patterns: string[],
      options: { query: string; import: string; eager: true },
    ): Record<string, string>;
    glob(patterns: string[]): Record<string, () => Promise<unknown>>;
  }
}

// The units under test are located by name, so the suite does not depend on
// which file holds them.
const sources = import.meta.glob(["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}"], {
  query: "?raw",
  import: "default",
  eager: true,
});
const modules = import.meta.glob(["../**/*.{ts,tsx}", "!../**/*.test.{ts,tsx}"]);

async function find<T>(name: string): Promise<T> {
  const defines = new RegExp(`(function|const|class)\\s+${name}\\b`);
  const path = Object.keys(sources).find((key) => defines.test(sources[key]));
  if (!path) throw new Error(`no source file defines ${name}`);
  const module = (await modules[path]()) as Record<string, unknown>;
  return (module[name] ?? module.default) as T;
}

interface Entry {
  id: number;
  kind: string;
  category: string;
  title: string;
  state: string | null;
  error: boolean;
  details: { id: string; label: string | null; content: string }[];
}

let seq = 0;

function anEvent(
  type: string,
  message: string | null,
  data: Record<string, unknown> = {},
  level = "info",
): RunEvent {
  seq += 1;
  return {
    id: seq,
    run_id: "run_1",
    seq,
    type,
    level,
    message,
    data,
    created_at: "2026-12-19T12:00:00Z",
  } as RunEvent;
}

const started = (phase: string) => anEvent("phase.started", `Start ${phase}`, { phase });
const finished = (phase: string) => anEvent("phase.finished", `End ${phase}`, { phase });
const step = (check: string, state: string) =>
  anEvent("log", `${check} is ${state}`, { stream: "checks", kind: "progress", check, state });
const tool = (target: string) =>
  anEvent("log", `Read: ${target}`, {
    stream: "agent",
    kind: "tool",
    tool: "Read",
    input: { file_path: target },
  });
const output = (text: string) => anEvent("log", text, { stream: "checks" });
const said = (text: string) => anEvent("log", text, { stream: "agent" });
const failure = (text: string) => anEvent("error", text, {}, "error");

describe("buildLogEntries", () => {
  let build: (events: RunEvent[]) => Entry[];

  beforeAll(async () => {
    build = await find("buildLogEntries");
  });

  it("builds nothing from nothing", () => {
    expect(build([])).toEqual([]);
  });

  it("folds a phase visit into one passed entry", () => {
    const entries = build([started("prepare"), finished("prepare")]);
    expect(entries.map((e) => [e.kind, e.category, e.state])).toEqual([
      ["phase", "phase", "passed"],
    ]);
  });

  it("keeps an unfinished phase running", () => {
    expect(build([started("prepare")])[0].state).toBe("running");
  });

  it("gives each visit of a phase its own entry", () => {
    const entries = build([
      started("orchestrator"),
      finished("orchestrator"),
      started("orchestrator"),
      finished("orchestrator"),
    ]);
    expect(entries).toHaveLength(2);
    expect(new Set(entries.map((e) => e.id)).size).toBe(2);
  });

  it.each([
    ["lint", "passed", false],
    ["lint", "failed", true],
    ["setup", "failed", true],
    ["tools", "passed", false],
  ])("folds the %s step that %s into one entry", (check, state, error) => {
    const entries = build([step(check, "running"), step(check, state)]);
    expect(entries.map((e) => [e.kind, e.state, e.error])).toEqual([["check", state, error]]);
  });

  it("keeps an unfinished step running", () => {
    const entries = build([step("lint", "running")]);
    expect(entries.map((e) => [e.kind, e.state, e.error])).toEqual([["check", "running", false]]);
  });

  it("keeps different checks apart", () => {
    const entries = build([
      step("lint", "running"),
      step("lint", "passed"),
      step("test", "running"),
    ]);
    expect(entries.map((e) => e.state)).toEqual(["passed", "running"]);
  });

  it("folds consecutive agent activity into one entry with every step", () => {
    const entries = build([tool("a.py"), tool("b.py")]);
    expect(entries.map((e) => e.kind)).toEqual(["activity"]);
    const details = JSON.stringify(entries[0].details);
    expect(details).toContain("a.py");
    expect(details).toContain("b.py");
  });

  it("starts new activity after an interruption", () => {
    const entries = build([tool("a.py"), started("checks"), tool("b.py")]);
    expect(entries.map((e) => e.kind)).toEqual(["activity", "phase", "activity"]);
  });

  it("titles thinking", () => {
    const entries = build([anEvent("log", "hmm", { stream: "agent", kind: "thinking" })]);
    expect(entries.map((e) => [e.kind, e.title])).toEqual([["activity", "Thinking"]]);
  });

  it("folds a block of technical output into one entry", () => {
    const entries = build([output("first line"), output("second line")]);
    expect(entries.map((e) => [e.kind, e.title])).toEqual([["output", "Technical output"]]);
    const details = JSON.stringify(entries[0].details);
    expect(details).toContain("first line");
    expect(details).toContain("second line");
  });

  it("gives each message its own entry", () => {
    const entries = build([said("First answer"), said("Second answer")]);
    expect(entries.map((e) => e.kind)).toEqual(["message", "message"]);
  });

  it("drops a message that is only a result line", () => {
    expect(build([said('OPENFACTORY_RESULT: {"status":"done"}')])).toEqual([]);
  });

  const shown = (entries: Entry[]) =>
    entries.flatMap((e) => [e.title, ...e.details.map((d) => d.content)]).join("\n");

  it("drops a message that is only a valid payload", () => {
    const payload = 'OPENFACTORY_RESULT: {"status":"done","summary":"Raised x"}';
    expect(build([said(payload)])).toEqual([]);
  });

  it("drops a message that is only a fenced payload", () => {
    expect(build([said('```json\nOPENFACTORY_RESULT: {"status":"done"}\n```')])).toEqual([]);
  });

  it("shows a message that starts with the result prefix but is no payload", () => {
    const text = "OPENFACTORY_RESULT: is the line every answer ends with";
    const entries = build([said(text)]);
    expect(entries).toHaveLength(1);
    expect(shown(entries)).toContain(text);
  });

  it("shows the prose around a payload once, without the payload", () => {
    const text = shown(
      build([
        said('Before the verdict\nOPENFACTORY_RESULT: {"status":"done"}\nAfter the verdict'),
      ]),
    );
    expect(text.split("Before the verdict")).toHaveLength(2);
    expect(text.split("After the verdict")).toHaveLength(2);
    expect(text).not.toContain("OPENFACTORY_RESULT");
    expect(text).not.toContain('"status"');
  });

  it("titles the creation of a run", () => {
    expect(build([anEvent("run.created", null)])[0].title).toBe("Run created");
  });

  it("marks an error entry", () => {
    expect(build([failure("boom")])[0].error).toBe(true);
  });

  const status = (value: string) =>
    anEvent("run.status", "unrelated message", { status: value });
  const titles = (events: RunEvent[]) => build(events).map((e) => e.title);

  it("shows the task under the creation of a run", () => {
    const [entry] = build([anEvent("run.created", "Add a health check")]);
    expect(entry.title).toBe("Run created");
    expect(entry.details.map((d) => [d.label, d.content])).toEqual([
      ["task", "Add a health check"],
    ]);
  });

  it("adds no task detail for an empty message", () => {
    const [entry] = build([anEvent("run.created", "")]);
    expect(entry.details.filter((d) => d.label === "task")).toEqual([]);
  });

  it.each([
    ["running", "Run started"],
    ["succeeded", "Run succeeded"],
    ["failed", "Run failed"],
    ["cancelled", "Run cancelled"],
  ])("titles a %s status from the status alone", (value, title) => {
    expect(titles([status(value)])).toEqual([title]);
  });

  it("leaves out a failed status after an error was shown", () => {
    const result = titles([failure("boom"), said("still here"), status("failed")]);
    expect(result).toHaveLength(2);
    expect(result).not.toContain("Run failed");
  });

  it("leaves out an immediately repeated status title", () => {
    expect(titles([status("running"), status("running")])).toEqual(["Run started"]);
  });

  it("keeps a status title repeated after another entry", () => {
    const result = titles([status("running"), said("working"), status("running")]);
    expect(result.filter((title) => title === "Run started")).toHaveLength(2);
  });

  it("titles an answer with the response", () => {
    expect(titles([anEvent("interrupt.answered", "Yes, add a test")])).toEqual([
      "Answer: Yes, add a test",
    ]);
  });
});

describe("LogStream", () => {
  type Props = { events: RunEvent[]; connection: ConnectionState };
  let LogStream: ComponentType<Props>;

  beforeAll(async () => {
    LogStream = await find("LogStream");
    Element.prototype.scrollIntoView = vi.fn();
    Element.prototype.scrollTo = vi.fn();
  });

  afterEach(cleanup);

  const show = (events: RunEvent[]) =>
    render(<LogStream events={events} connection="live" />);
  const button = (name: string | RegExp) => screen.getByRole("button", { name });
  const running = () => screen.queryByRole("status", { name: "Running" });
  const page = () => document.body.textContent ?? "";
  const current = () => {
    const marked = document.querySelectorAll('[aria-current="true"][data-entry-id]');
    expect(marked).toHaveLength(1);
    return marked[0];
  };

  it("shows no entries and no indicator without events", () => {
    show([]);
    expect(document.querySelector("[data-entry-id]")).toBeNull();
    expect(running()).toBeNull();
  });

  it("hides technical details until Details is pressed", () => {
    show([output("installing left-pad 1.0")]);
    expect(page()).not.toContain("installing left-pad");
    expect(button("Details").getAttribute("aria-pressed")).toBe("false");
    fireEvent.click(button("Details"));
    expect(button("Details").getAttribute("aria-pressed")).toBe("true");
    expect(page()).toContain("installing left-pad");
  });

  it("opens and closes a single entry", () => {
    show([output("installing left-pad 1.0")]);
    const toggle = button("Show details");
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    fireEvent.click(toggle);
    expect(button("Hide details").getAttribute("aria-expanded")).toBe("true");
    expect(page()).toContain("installing left-pad");
    fireEvent.click(button("Hide details"));
    expect(page()).not.toContain("installing left-pad");
  });

  it("counts the steps of an activity with more than one", () => {
    show([tool("a.py"), tool("b.py")]);
    expect(button("Show details (2 steps)")).toBeTruthy();
  });

  it("counts no steps for a single one", () => {
    show([tool("a.py")]);
    expect(button("Show details")).toBeTruthy();
    expect(page()).not.toContain("steps)");
  });

  it.each([
    ["Logs", ["boom"], ["Start prepare"]],
    ["Phases", ["Start prepare"], ["boom"]],
  ])("filters by %s and restores with All", (filter, kept, dropped) => {
    show([started("prepare"), failure("boom")]);
    fireEvent.click(button(filter));
    for (const text of kept) expect(page()).toContain(text);
    for (const text of dropped) expect(page()).not.toContain(text);
    fireEvent.click(button("All"));
    for (const text of dropped) expect(page()).toContain(text);
  });

  it.each([
    ["phase", () => [started("prepare")]],
    ["check", () => [step("lint", "running")]],
    ["activity", () => [started("prepare"), tool("a.py")]],
  ])("indicates a running %s", (_, events) => {
    show(events());
    expect(running()).not.toBeNull();
  });

  it("drops the indicator once nothing runs", () => {
    show([
      started("checks"),
      step("lint", "running"),
      step("lint", "passed"),
      finished("checks"),
    ]);
    expect(running()).toBeNull();
  });

  it("offers the three jump targets", () => {
    show([]);
    const select = screen.getByRole<HTMLSelectElement>("combobox", { name: "Jump target" });
    expect(Array.from(select.options, (o) => [o.value, o.textContent])).toEqual([
      ["phase", "Phase"],
      ["decision", "Decision"],
      ["error", "Error"],
    ]);
  });

  it("jumps to the latest entry", () => {
    show([said("first words"), said("last words")]);
    fireEvent.click(button("Latest"));
    expect(current().textContent).toContain("last words");
  });

  it("moves between entries of the chosen target", () => {
    show([failure("first boom"), said("between"), failure("second boom"), said("tail")]);
    fireEvent.change(screen.getByRole("combobox", { name: "Jump target" }), {
      target: { value: "error" },
    });
    fireEvent.click(button("Latest"));
    fireEvent.click(button("Previous"));
    expect(current().textContent).toContain("second boom");
    fireEvent.click(button("Previous"));
    expect(current().textContent).toContain("first boom");
    fireEvent.click(button("Next"));
    expect(current().textContent).toContain("second boom");
  });

  it.each([
    [
      "phase",
      () => [started("prepare"), finished("prepare"), said("a"), started("checks"), said("b")],
    ],
    [
      "decision",
      () => [
        anEvent("interrupt.answered", "first"),
        said("a"),
        anEvent("interrupt.answered", "second"),
        said("b"),
      ],
    ],
    ["error", () => [step("lint", "failed"), said("a"), step("test", "failed"), said("b")]],
  ])("jumps between %s entries only", (target, events) => {
    show(events());
    fireEvent.change(screen.getByRole("combobox", { name: "Jump target" }), {
      target: { value: target },
    });
    const entries = Array.from(document.querySelectorAll("[data-entry-id]"));
    expect(entries).toHaveLength(4);
    fireEvent.click(button("Latest"));
    fireEvent.click(button("Previous"));
    expect(current()).toBe(entries[2]);
    fireEvent.click(button("Previous"));
    expect(current()).toBe(entries[0]);
    fireEvent.click(button("Next"));
    expect(current()).toBe(entries[2]);
  });

  it("labels entries with their kind and no old badges", () => {
    show([anEvent("run.created", null), said("hello")]);
    const kinds = Array.from(document.querySelectorAll("[data-entry-id]"), (entry) =>
      entry.getAttribute("data-entry-kind"),
    );
    expect(kinds).toHaveLength(2);
    expect(kinds[1]).toBe("message");
    expect(screen.getByText("Run created")).toBeTruthy();
    expect(screen.queryByText("agent")).toBeNull();
    expect(page()).not.toContain("run.created");
  });
});

describe("FormattedContent", () => {
  let FormattedContent: ComponentType<{ content: string }>;

  beforeAll(async () => {
    FormattedContent = await find("FormattedContent");
  });

  afterEach(cleanup);

  const show = (content: string) => render(<FormattedContent content={content} />).container;

  it("renders nothing readable for empty content", () => {
    expect(show("").textContent).toBe("");
  });

  it("renders Markdown", () => {
    const container = show("# Title\n\nSome **bold** text");
    expect(screen.getByRole("heading").textContent).toBe("Title");
    expect(container.querySelector("strong")?.textContent).toBe("bold");
  });

  it("indents JSON", () => {
    expect(show('{"alpha":1,"beta":[2]}').textContent).toMatch(/\n\s+"beta"/);
  });

  it("keeps broken JSON readable", () => {
    expect(show('{"alpha":').textContent).toContain('{"alpha":');
  });

  it.each(["http://example.test/a", "https://example.test/a"])("links %s", (url) => {
    expect(show(`[go](${url})`).querySelector("a")?.getAttribute("href")).toBe(url);
  });

  it.each([
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    "data:text/html,x",
    "mailto:a@example.test",
    "ftp://example.test/a",
  ])("does not link %s", (url) => {
    expect(show(`[go](${url})`).querySelector("a[href]")).toBeNull();
  });
});
