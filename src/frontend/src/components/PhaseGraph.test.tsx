import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Run, Step } from "../lib/types";
import { PhaseGraph } from "./PhaseGraph";
import { aRun } from "./runs.test-helper";
import { aStep } from "./steps/steps.test-helper";

const RUNNING = { status: "running", ended_at: null } as const;
const WAITING = { status: "waiting", ended_at: null } as const;
const FAILED = { outcome: "failed" } as const;

/** Finished steps of these phases, after the human's task; the last one as given. */
function walk(phases: string, last: Partial<Step> = {}): Step[] {
  const names = ["human", ...phases.split(" ")];
  return names.map((phase, number) => aStep(number, phase, number === names.length - 1 ? last : {}));
}

/** `walk`, with the steps of this phase as given. */
function walkWith(phases: string, phase: string, facts: Partial<Step>, last: Partial<Step> = {}): Step[] {
  return walk(phases, last).map((step) => (step.phase === phase ? { ...step, ...facts } : step));
}

const TO_CODE = "prepare orchestrator tester orchestrator implementer";
const TO_CHECKS = `${TO_CODE} orchestrator commit rebase checks`;
const TO_REVIEW = `${TO_CHECKS} quality tests implementation_reviewer`;
const coding = () => walk(TO_CODE, RUNNING);
const committing = () => walk(`${TO_CODE} orchestrator commit`, RUNNING);

type ScrollGesture = "wheel" | "touchmove";

// jsdom does no layout and has no scrolling, so the timeline's one scroll
// call is stubbed here and every auto-follow behavior is asserted through
// it: what it scrolled to, when it stayed quiet, and when it resumed.
const scrollIntoView = vi.fn();

// Raw Event instances instead of fireEvent's shorthand constructors: jsdom
// does not implement every event class, and the timeline listens for the
// event name only. fireEvent still wraps the dispatch for React.
function manualScroll(kind: ScrollGesture): void {
  fireEvent(window, new Event(kind));
}

function card(name: RegExp): HTMLElement {
  return screen.getByRole("button", { name });
}

/** The card of that name is open. */
function expectOpen(name: RegExp): void {
  expect(card(name).getAttribute("aria-expanded")).toBe("true");
}

function expectTexts(...texts: string[]): void {
  for (const text of texts) expect(screen.getByText(text)).toBeTruthy();
}

function renderGraph(steps: Step[], run: Run = aRun()) {
  return render(<PhaseGraph steps={steps} run={run} />);
}

/** The phase labels as the timeline lists them, top to bottom. */
function phaseLabels(): string[] {
  const list = screen.getByRole("list", { name: "Run phases" });
  return Array.from(list.querySelectorAll<HTMLButtonElement>("button[aria-controls]")).map(
    (button) => (button.getAttribute("aria-label") ?? "").split(" — ")[0],
  );
}

function advanceToCommit(view: ReturnType<typeof renderGraph>): void {
  view.rerender(<PhaseGraph steps={committing()} run={aRun()} />);
}

/** The card a header button controls. */
function panelOf(header: HTMLElement): HTMLElement | null {
  return document.getElementById(header.getAttribute("aria-controls") ?? "");
}

describe("PhaseGraph", () => {
  beforeEach(() => {
    scrollIntoView.mockClear();
    Element.prototype.scrollIntoView =
      scrollIntoView;
  });

  it("lists every implement phase in workflow order", () => {
    renderGraph(coding());

    expect(phaseLabels()).toEqual([
      "Prepare",
      "Orchestrator",
      "Tester",
      "Implementer",
      "Clarify",
      "Commit",
      "Rebase",
      "Checks",
      "Quality",
      "Escalate",
      "Tests",
      "Implementation reviewer",
      "Publish",
      "Your review",
      "Merge",
      "Done",
    ]);
  });

  it("lists every plan phase and follows the planner's interview", () => {
    renderGraph(walk("prepare interview", RUNNING), aRun({ workflow: "plan" }));

    expect(phaseLabels()).toEqual([
      "Prepare",
      "Interview",
      "Clarify",
      "Plan reviewer",
      "Escalation",
      "Confirm",
      "File",
      "Done",
    ]);
    // the interview is the focused phase: open, with its transitions
    expectOpen(/^Interview — running/);
    expectTexts(
      "the planner refines the idea with you",
      "plan proposed → Plan reviewer",
      "planner asks → Clarify",
    );
  });

  it("expands the active phase with hint, status, and every immediate transition", () => {
    renderGraph(coding());

    expectOpen(/^Implementer — running/);
    // every other phase stays closed but present
    for (const name of [/^Prepare — done/, /^Clarify — pending/, /^Checks — pending/]) {
      expect(screen.getByRole("button", { name }).getAttribute("aria-expanded")).toBe("false");
    }

    expectTexts(
      "writes the code, then reports back",
      "Step 5",
      "result or question returns → Orchestrator",
      "conflict → continue rebase → Rebase",
      "rounds ×N → Escalate",
    );
  });

  it("shows that a run waits for an AI account, not for an answer", () => {
    const steps = walk(`${TO_CODE} clarify`, { ...WAITING, asks: "account" });
    renderGraph(steps, aRun({ status: "needs_input" }));

    expectOpen(/^Clarify — waiting for an AI account/);
  });

  it.each([
    ["prepare orchestrator clarify", "answered → the orchestrator → Orchestrator"],
    [`${TO_REVIEW} clarify`, "answered → the implementation reviewer → Implementation reviewer"],
  ])("returns the answer of %s only to whoever asked", (phases, back) => {
    renderGraph(walk(phases, { ...WAITING, asks: "clarification" }), aRun({ status: "needs_input" }));

    expectOpen(/^Clarify — waiting for you/);
    expectTexts("an agent has a question — your answer goes back to whoever asked", back);
    expect(screen.getAllByText(/^answered → /)).toHaveLength(1);
  });

  it("shows the questions and the revision notes of a plan on one card", () => {
    const steps = walk("prepare interview ask interview plan_reviewer confirm revise", WAITING);
    renderGraph(steps, aRun({ workflow: "plan", status: "needs_input" }));

    expectOpen(/^Clarify — waiting for you · 2 visits/);
    expectTexts("Step 3", "done · 1m 5s → Interview", "Step 7");
  });

  it("walks an implementation reviewer rejection back into the relay", () => {
    const steps = walkWith(`${TO_REVIEW} orchestrator`, "implementation_reviewer", FAILED, RUNNING);
    renderGraph(steps);

    // the rejection goes back to the orchestrator, which decides the next
    // delegate: the routing round is the run's focus.
    expectOpen(/^Orchestrator — running · 4 visits/);
    // the verdict is spent, its card says how it ended and where the run went
    fireEvent.click(card(/^Implementation reviewer — found problems/));
    expectTexts(
      "found problems · 1m 5s → Orchestrator",
      // the transitions name the relay the verdict can still re-enter
      "approved → Publish",
      "rejected → route back → Orchestrator",
    );
  });

  it("parks a plan run on the confirm card with both of its choices", () => {
    renderGraph(
      walk("prepare interview plan_reviewer confirm", WAITING),
      aRun({ workflow: "plan", status: "needs_input" }),
    );

    expectOpen(/^Confirm — waiting for you/);
    expectTexts("file the issues → File", "keep refining → Clarify");
  });

  it.each([
    [TO_CHECKS, "checks", /^Checks — found problems/],
    [TO_REVIEW, "implementation_reviewer", /^Implementation reviewer — found problems/],
    [`${TO_CODE} orchestrator commit rebase`, "rebase", /^Rebase — found problems/],
  ])("parks a loop that reached its bound on the escalate card, after %s", (phases, phase, stopped) => {
    renderGraph(
      walkWith(`${phases} escalation`, phase, FAILED, WAITING),
      aRun({ status: "needs_input" }),
    );

    // the decision is the whole run's pause; what failed keeps its own state
    expectOpen(/^Escalate — waiting for you/);
    expectTexts("the run needs a decision from you to go on", "continue → Orchestrator");
    expect(card(stopped)).toBeTruthy();
  });

  it("ends a succeeded run without implying further transitions", () => {
    renderGraph(walk(`${TO_REVIEW} publish pr_review merge done`), aRun({ status: "succeeded" }));

    // nothing is in progress, so no card opens itself and the page never moves
    const headers = within(screen.getByRole("list")).getAllByRole("button");
    expect(headers).toHaveLength(16);
    expect(headers.every((button) => button.getAttribute("aria-expanded") === "false")).toBe(true);
    expect(scrollIntoView).not.toHaveBeenCalled();

    // phases the run never needed are marked as such, not forgotten;
    // the routing the run passed through stands done
    expect(screen.getByRole("button", { name: /^Orchestrator — done/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^Clarify — not needed/ })).toBeTruthy();
    expect(screen.queryByText("get a fresh copy of the repository")).toBeNull();

    // opening a card reveals where the run ended, never where it could go
    fireEvent.click(screen.getByRole("button", { name: /^Commit — done/ }));
    expect(screen.getByText("The run has ended — no further transitions.")).toBeTruthy();
    expect(screen.queryByText("→ Rebase")).toBeNull();
  });

  it("focuses the phase a failed run died on, without next steps", () => {
    renderGraph(walk(TO_CHECKS, { status: "failed", outcome: "unavailable" }), aRun({ status: "failed" }));

    expectOpen(/^Checks — failed/);
    expect(screen.getByText("The run has ended — no further transitions.")).toBeTruthy();
    expect(screen.queryByText("checks pass → Quality")).toBeNull();
    expect(screen.queryByText("fails → route back → Orchestrator")).toBeNull();
  });

  it("keeps every visit of a retried phase", () => {
    const phases = `${TO_CHECKS} orchestrator implementer`;
    renderGraph(walkWith(phases, "checks", FAILED, RUNNING));

    expectOpen(/^Implementer — running · 2 visits/);
    // the step's number, as the list of steps has it
    expectTexts("Step 5", "done · 1m 5s → Orchestrator", "Step 11");
    // the gate that sent the run back stays at its failure
    expect(card(/^Checks — found problems/)).toBeTruthy();
  });

  it("opens and closes any phase through its disclosure control", () => {
    renderGraph(coding());

    const prepare = screen.getByRole("button", { name: /^Prepare — done/ });
    expect(prepare.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("get a fresh copy of the repository")).toBeNull();

    fireEvent.click(prepare);
    expect(prepare.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("get a fresh copy of the repository")).toBeTruthy();
    // the control is wired to the region it reveals
    const panel = panelOf(prepare);
    expect(panel).toBeTruthy();
    expect(panel?.textContent).toContain("done · 1m 5s → Orchestrator");

    fireEvent.click(prepare);
    expect(prepare.getAttribute("aria-expanded")).toBe("false");
    expect(panelOf(prepare)).toBeTruthy();
    expect(screen.queryByText("get a fresh copy of the repository")).toBeNull();
  });

  function expectAgentTransitions(): void {
    fireEvent.click(screen.getByRole("button", { name: /^Orchestrator — done/ }));
    expect(screen.getByText("delegates to tester → Tester")).toBeTruthy();
    expect(screen.getByText("delegates to implementer → Implementer")).toBeTruthy();
    expect(screen.getByText("delegates to commit → Commit")).toBeTruthy();
    expect(screen.getByText("orchestrator asks → Clarify")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^Tester — done/ }));
    const testerPanel = panelOf(screen.getByRole("button", { name: /^Tester — done/ }));
    expect(testerPanel?.textContent).toContain("result or question returns → Orchestrator");
    expect(testerPanel?.textContent).toContain("conflict → continue rebase → Rebase");
    expect(testerPanel?.textContent).toContain("rounds ×N → Escalate");

    // the implementer is the run's focus, so its card is already open —
    // reading it directly, no toggle.
    const implementerPanel = panelOf(
      screen.getByRole("button", { name: /^Implementer — running/ }),
    );
    expect(implementerPanel?.textContent).toContain("result or question returns → Orchestrator");
    expect(implementerPanel?.textContent).toContain("conflict → continue rebase → Rebase");
    expect(implementerPanel?.textContent).toContain("rounds ×N → Escalate");
  }

  function expectGateTransitions(): void {
    fireEvent.click(screen.getByRole("button", { name: /^Checks — pending/ }));
    expect(screen.getByText("checks pass → Quality")).toBeTruthy();
    expect(screen.getByText("fails → route back → Orchestrator")).toBeTruthy();
    expect(screen.getByText("fails ×N → Escalate")).toBeTruthy();
    expect(screen.queryByText("checks pass → Tests")).toBeNull();

    // scoped to its panel: the Checks card, still open, shares two strings
    const quality = screen.getByRole("button", { name: /^Quality — pending/ });
    fireEvent.click(quality);
    const qualityPanel = panelOf(quality)!;
    expect(
      within(qualityPanel).getByText("check the code for complexity, duplication, and source rules"),
    ).toBeTruthy();
    const transitions = [
      "quality passes → Tests",
      "fails → route back → Orchestrator",
      "fails ×N → Escalate",
    ];
    const positions = transitions.map((text) => {
      expect(within(qualityPanel).getByText(text)).toBeTruthy();
      return qualityPanel.textContent.indexOf(text);
    });
    expect(positions).toEqual([...positions].sort((a, b) => a - b));
  }

  function expectPublicationTransitions(): void {
    fireEvent.click(screen.getByRole("button", { name: /^Rebase — pending/ }));
    expect(screen.getByText("→ Checks")).toBeTruthy();
    expect(screen.getByText("conflict → route back → Orchestrator")).toBeTruthy();
    expect(screen.getByText("conflicts ×N → Escalate")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^Implementation reviewer — pending/ }));
    expect(screen.getByText("approved → Publish")).toBeTruthy();
    expect(screen.getByText("implementation reviewer asks → Clarify")).toBeTruthy();
    expect(screen.getByText("rejected → route back → Orchestrator")).toBeTruthy();
    expect(screen.getByText("rejected ×N → Escalate")).toBeTruthy();
    expect(screen.getByText("no pull requests → Done")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /^Your review — pending/ }));
    expect(screen.getByText("→ Merge")).toBeTruthy();
    expect(screen.getByText("no PR opened → Done")).toBeTruthy();
  }

  it("exposes every phase's transitions through its disclosure", () => {
    renderGraph(coding());

    // in this order: later assertions rely on which cards are already open
    expectAgentTransitions();
    expectGateTransitions();
    expectPublicationTransitions();
  });

  it("scrolls the focused phase into view and follows phase changes", () => {
    const view = renderGraph(coding());

    // the page moved to where the run stands, and that card is marked as
    // the current step
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("listitem", { current: "step" }).textContent).toContain("Implementer");

    // a live event moves the run to Commit — the page follows
    advanceToCommit(view);
    expect(scrollIntoView).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("listitem", { current: "step" }).textContent).toContain("Commit");
    // the new focus opens itself with its details and next steps, and the
    // card the run left behind folds again
    expect(
      screen.getByText(
        "save the change as one commit",
      ),
    ).toBeTruthy();
    expect(screen.getByText("→ Rebase")).toBeTruthy();
    expect(
      screen.queryByText("writes the code, then reports back"),
    ).toBeNull();
  });

  it("hands control to the reader on the first manual scroll", () => {
    const view = renderGraph(coding());

    // while following, the focused phase is brought into view and no jump
    // bar is needed
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Jump to current" })).toBeNull();

    // the reader scrolls by hand
    manualScroll("wheel");

    // a phase change now updates the cards but never moves the page
    advanceToCommit(view);
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(
      screen.getByText(
        "save the change as one commit",
      ),
    ).toBeTruthy();

    // the sticky bar keeps the current phase one tap away
    const bar = screen.getByText("Current").closest("div");
    expect(bar?.textContent).toContain("Commit");
    expect(bar?.textContent).toContain("running");
    expect(screen.getByRole("button", { name: "Jump to current" })).toBeTruthy();
  });

  it("restores following from the jump bar", () => {
    const view = renderGraph(coding());

    // touch browsing disables the follow too
    manualScroll("touchmove");
    advanceToCommit(view);
    expect(scrollIntoView).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole("button", { name: "Jump to current" }));

    // the run takes the page back to its focus
    expect(scrollIntoView).toHaveBeenCalledTimes(2);
    expect(screen.getByRole("listitem", { current: "step" }).textContent).toContain("Commit");
    expect(screen.queryByRole("button", { name: "Jump to current" })).toBeNull();

    // and a navigation key hands control to the reader again
    fireEvent.keyDown(window, { key: "PageDown" });
    expect(screen.getByRole("button", { name: "Jump to current" })).toBeTruthy();
  });
});
