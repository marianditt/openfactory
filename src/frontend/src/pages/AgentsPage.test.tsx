import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { aConfig, anAccount, renderApp } from "../test/data";
import AgentsPage from "./AgentsPage";

const api = vi.hoisted(() => ({
  agents: vi.fn(),
  config: vi.fn(),
  accounts: vi.fn(),
  accountModels: vi.fn(),
  setAgentModels: vi.fn(),
}));
vi.mock("../lib/api", () => ({ api }));

// Surrounding whitespace, tabs, CRLF and markup characters: any trimming,
// normalising or escaping changes the string.
const PLANNER_SKILL =
  '\n  # planner-marker\r\n\r\n\t- quote "double" \'single\' `tick`\n<b>&amp;</b> ${HOME} \\n café ✓ 🚀  \n\n';

const AGENTS = [
  { name: "planner", description: "Plans the work.", skill: PLANNER_SKILL, models: [] },
  { name: "coder", description: "Writes the code.", skill: "# coder-marker\nShip it.\n", models: [] },
  { name: "implementation_reviewer", description: "Reviews the change.", skill: "# implementation_reviewer-marker\nRead it.\n", models: [] },
];

const writeText = vi.fn<(text: string) => Promise<void>>();

beforeEach(() => {
  vi.resetAllMocks();
  api.agents.mockResolvedValue(AGENTS);
  api.config.mockResolvedValue(aConfig());
  api.accounts.mockResolvedValue([anAccount()]);
  api.accountModels.mockResolvedValue([]);
  writeText.mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { configurable: true, value: { writeText } });
});

afterEach(() => {
  vi.useRealTimers();
  Reflect.deleteProperty(navigator, "clipboard");
});

async function openPage() {
  renderApp(<AgentsPage />);
  await screen.findByText(AGENTS[0].description);
  for (const toggle of screen.getAllByText("Details")) fireEvent.click(toggle);
}

/** The smallest block around one agent's skill text that holds a copy button. */
function skillSection(agent: string) {
  const pre = Array.from(document.querySelectorAll("pre")).find((el) => el.textContent?.includes(`${agent}-marker`));
  if (!pre) throw new Error(`no preformatted skill text for ${agent}`);

  let node = pre.parentElement;
  while (node && within(node).queryAllByRole("button", { name: "Copy skill" }).length === 0) {
    node = node.parentElement;
  }
  if (!node) throw new Error(`no "Copy skill" button next to the skill of ${agent}`);

  // A wider block would mean the button is not in this agent's own section.
  expect(node.querySelectorAll("pre")).toHaveLength(1);
  return { node, pre, button: within(node).getByRole("button", { name: "Copy skill" }) };
}

function pendingWrite() {
  let resolve!: () => void;
  let reject!: (error: Error) => void;
  writeText.mockReturnValue(
    new Promise<void>((yes, no) => {
      resolve = yes;
      reject = no;
    }),
  );
  return { resolve, reject };
}

/** Runs one step inside an async act, so settled promises reach the page. */
function actAndFlush(step: () => void) {
  return act(() => {
    step();
    return Promise.resolve();
  });
}

describe("AgentsPage skill copy button", () => {
  it("names the agents in plain words", async () => {
    await openPage();
    const names = screen.getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent);
    expect(names).toEqual(["Planner", "Coder", "Implementation reviewer"]);
  });

  it("puts one copy button in the Details section of every agent", async () => {
    await openPage();

    expect(screen.getAllByRole("button", { name: "Copy skill" })).toHaveLength(AGENTS.length);
    for (const agent of AGENTS) {
      const { button, pre } = skillSection(agent.name);
      expect(button.closest("details")).toBe(pre.closest("details"));
    }
  });

  it("writes the skill exactly as held, once", async () => {
    await openPage();

    await actAndFlush(() => fireEvent.click(skillSection("planner").button));

    expect(writeText.mock.calls).toEqual([[PLANNER_SKILL]]);
  });

  it("copies the skill of the card the button belongs to", async () => {
    await openPage();

    // Out of page order, so a shared "last" or "first" skill cannot pass.
    for (const agent of [AGENTS[1], AGENTS[2], AGENTS[0]]) {
      writeText.mockClear();
      await actAndFlush(() => fireEvent.click(skillSection(agent.name).button));
      expect(writeText.mock.calls).toEqual([[agent.skill]]);
    }
  });

  it("shows Copied on that button only, and only after the write succeeded", async () => {
    const write = pendingWrite();
    await openPage();
    const { node } = skillSection("coder");

    await actAndFlush(() => fireEvent.click(within(node).getByRole("button", { name: "Copy skill" })));
    expect(screen.queryByText("Copied")).toBeNull();

    await actAndFlush(() => write.resolve());

    const copied = within(node).getByText("Copied").closest("button");
    expect(copied?.textContent?.trim()).toBe("Copied");
    expect(screen.getAllByText("Copied")).toHaveLength(1);
  });

  it("keeps the Copy skill button when the write is rejected", async () => {
    const write = pendingWrite();
    await openPage();
    const { node, button } = skillSection("coder");

    await actAndFlush(() => fireEvent.click(button));
    expect(writeText).toHaveBeenCalledTimes(1);

    await actAndFlush(() => write.reject(new Error("denied")));

    expect(screen.queryByText("Copied")).toBeNull();
    expect(within(node).getByRole("button", { name: "Copy skill" }).textContent?.trim()).toBe("Copy");
  });

  /** One agent's copy button, looked up by the accessible name it has now. */
  function copyButton(agent: string) {
    const { node } = skillSection(agent);
    return (name: "Copy skill" | "Copied") => within(node).getByRole("button", { name });
  }

  const press = (button: HTMLElement) => actAndFlush(() => fireEvent.click(button));
  const elapse = (ms: number) => actAndFlush(() => vi.advanceTimersByTime(ms));

  it("returns to Copy exactly 2000 ms after each press", async () => {
    await openPage();
    const button = copyButton("coder");
    // Only once the page has loaded: waiting for it needs real timers.
    vi.useFakeTimers();

    expect(button("Copy skill").textContent?.trim()).toBe("Copy");

    for (const copy of [1, 2]) {
      await press(button("Copy skill"));
      expect(writeText.mock.calls).toEqual(Array(copy).fill([AGENTS[1].skill]));
      expect(button("Copied").textContent?.trim()).toBe("Copied");

      await elapse(1999);
      expect(button("Copied").textContent?.trim()).toBe("Copied");

      await elapse(1);
      expect(button("Copy skill").textContent?.trim()).toBe("Copy");
    }
  });

  it("restarts the 2000 ms window on a second press while Copied", async () => {
    await openPage();
    const button = copyButton("coder");
    vi.useFakeTimers();

    await press(button("Copy skill"));
    await elapse(1500);
    await press(button("Copied"));
    expect(writeText.mock.calls).toEqual(Array(2).fill([AGENTS[1].skill]));

    // The first press's deadline: its timer must no longer reset the button.
    await elapse(500);
    expect(button("Copied").textContent?.trim()).toBe("Copied");

    await elapse(1499);
    expect(button("Copied").textContent?.trim()).toBe("Copied");

    await elapse(1);
    expect(button("Copy skill").textContent?.trim()).toBe("Copy");
  });

  it("times each agent's button independently", async () => {
    await openPage();
    const coder = copyButton("coder");
    const planner = copyButton("planner");
    vi.useFakeTimers();

    await press(coder("Copy skill"));
    await elapse(1500);
    await press(planner("Copy skill"));

    await elapse(499);
    expect(coder("Copied").textContent?.trim()).toBe("Copied");
    expect(planner("Copied").textContent?.trim()).toBe("Copied");

    await elapse(1);
    expect(coder("Copy skill").textContent?.trim()).toBe("Copy");
    expect(planner("Copied").textContent?.trim()).toBe("Copied");

    await elapse(1499);
    expect(planner("Copied").textContent?.trim()).toBe("Copied");

    await elapse(1);
    expect(planner("Copy skill").textContent?.trim()).toBe("Copy");
  });
});
