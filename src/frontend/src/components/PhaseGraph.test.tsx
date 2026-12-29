import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Run, RunEvent } from "../lib/types";
import { PhaseGraph } from "./PhaseGraph";
import * as log from "./logEvents.test-helper";
import * as walks from "./phaseWalks.test-helper";
import { aRun } from "./runs.test-helper";

type Interruption = { id: string; kind: string; payload: Record<string, unknown> };

// The helpers are generic; these fix what they build to the application's event.
const started: (phase: string, message: string) => RunEvent = log.started;
const finished: (phase: string, message: string, data?: object) => RunEvent = log.finished;
const asked: (question: string, id: string, agent: string) => RunEvent = walks.asked;
const interrupted: (message: string, interrupt: Interruption) => RunEvent = walks.interrupted;
const escalated: (message: string, id: string, origin: string, choice?: string) => RunEvent =
  walks.escalated;
const routedToCommit: () => RunEvent[] = walks.routedToCommit;
const walkToCode: () => RunEvent[] = walks.walkToCode;
const walkToFailedChecks: () => RunEvent[] = walks.walkToFailedChecks;
const walkToRebase: () => RunEvent[] = walks.walkToRebase;
const walkToRejection: () => RunEvent[] = walks.walkToRejection;
const walkToReview: () => RunEvent[] = walks.walkToReview;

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

/** The card of that name is open. */
function expectOpen(name: RegExp): void {
  expect(screen.getByRole("button", { name }).getAttribute("aria-expanded")).toBe("true");
}

function expectTexts(...texts: string[]): void {
  for (const text of texts) expect(screen.getByText(text)).toBeTruthy();
}

function renderGraph(events: RunEvent[], run: Run = aRun()) {
  return render(<PhaseGraph events={events} run={run} />);
}

/** The phase labels as the timeline lists them, top to bottom. */
function phaseLabels(): string[] {
  const list = screen.getByRole("list", { name: "Run phases" });
  return Array.from(list.querySelectorAll<HTMLButtonElement>("button[aria-controls]")).map(
    (button) => (button.getAttribute("aria-label") ?? "").split(" — ")[0],
  );
}

/** Stream the run forward: the result returns, the orchestrator commits. */
function advanceToCommit(view: ReturnType<typeof renderGraph>, base: RunEvent[]): void {
  view.rerender(
    <PhaseGraph
      events={[...base, ...routedToCommit()]}
      run={aRun()}
    />,
  );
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
    renderGraph(walkToCode());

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
    renderGraph(
      [
        started("prepare", "Preparing workspace"),
        finished("prepare", "Workspace ready"),
        started("interview", "Refining the idea"),
      ],
      aRun({ workflow: "plan" }),
    );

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
    renderGraph(walkToCode());

    expectOpen(/^Implementer — running/);
    // every other phase stays closed but present
    for (const name of [/^Prepare — done/, /^Clarify — pending/, /^Checks — pending/]) {
      expect(screen.getByRole("button", { name }).getAttribute("aria-expanded")).toBe("false");
    }

    expectTexts(
      "writes the code, then reports back",
      "running — Implementing",
      "result returns → Orchestrator",
      "implementer asks → Clarify",
      "conflict → continue rebase → Rebase",
      "rounds ×N → Escalate",
    );
  });

  it("parks a waiting run on the clarify card, its return edge following return_to", () => {
    renderGraph(
      [
        ...walkToCode(),
        asked("Should the report write to stdout?", "int_1", "implementer"),
      ],
      aRun({ status: "needs_input" }),
    );

    expectOpen(/^Clarify — waiting/);
    // the implementer asked, so the card discloses the one return edge the
    // answer will actually take — never the orchestrator's.
    expectTexts(
      "an agent has a question — your answer goes back to whoever asked",
      "waiting — waiting for your answer",
      "answered → the implementer → Implementer",
    );
    expect(screen.queryByText("answered → the orchestrator → Orchestrator")).toBeNull();
  });

  it("shows that a run waits for an AI account, not for an answer", () => {
    renderGraph(
      [
        ...walkToCode(),
        interrupted("Waiting for an AI account", {
          id: "int_1",
          kind: "blocked",
          payload: { agent: "implementer", retry_at: null },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    expect(screen.getByRole("button", { name: /^Clarify — waiting/ })).toBeTruthy();
    expect(screen.getByText("waiting — waiting for an AI account")).toBeTruthy();
  });

  it("parks an orchestrator's question with the answer returning to the Orchestrator", () => {
    renderGraph(
      [
        started("prepare", "Preparing workspace"),
        finished("prepare", "Workspace ready"),
        started("orchestrator", "Routing the round"),
        asked("Which delegate should resolve this?", "int_4", "orchestrator"),
      ],
      aRun({ status: "needs_input" }),
    );

    expectOpen(/^Clarify — waiting/);
    expectTexts("waiting — waiting for your answer");
    // the routing round stays open while the human answers — the run
    // parks on the question, mid-round, never past it.
    expect(screen.getByRole("button", { name: /^Orchestrator — running/ })).toBeTruthy();
    // the answer resumes the orchestrator's own session at Orchestrator —
    // the only return edge the card discloses.
    expect(screen.getByText("answered → the orchestrator → Orchestrator")).toBeTruthy();
    expect(screen.queryByText("answered → the implementer → Implementer")).toBeNull();
  });

  it("parks a tester's question with the answer returning to Tester", () => {
    renderGraph(
      [
        started("prepare", "Preparing workspace"),
        finished("prepare", "Workspace ready"),
        started("orchestrator", "Routing the round"),
        finished("orchestrator", "Routed to tester"),
        started("tester", "Writing the tests"),
        asked("Should the tests import through the package?", "int_5", "tester"),
      ],
      aRun({ status: "needs_input" }),
    );

    expectOpen(/^Clarify — waiting/);
    expectTexts("waiting — waiting for your answer");
    // the testing round stays open while the human answers — the run
    // parks on the question, mid-test, never past it.
    expect(screen.getByRole("button", { name: /^Tester — running/ })).toBeTruthy();
    // the answer resumes the tester's own session at Tester — the only
    // return edge the card discloses.
    expect(screen.getByText("answered → the tester → Tester")).toBeTruthy();
    expect(screen.queryByText("answered → the implementer → Implementer")).toBeNull();
  });

  it("parks a reviewer's question with the answer returning to the implementation reviewer", () => {
    renderGraph(
      [
        ...walkToReview(),
        asked("Should the verdict weigh the fixture's own tests?", "int_6", "implementation_reviewer"),
      ],
      aRun({ status: "needs_input" }),
    );

    expectOpen(/^Clarify — waiting/);
    // the review round stays open while the human answers — asking is not
    // a verdict, so the run parks mid-judgment, never past it.
    expect(screen.getByRole("button", { name: /^Implementation reviewer — running/ })).toBeTruthy();
    // the answer resumes the implementation reviewer's own session at Agent Review — the
    // only return edge the card discloses.
    expect(screen.getByText("answered → the implementation reviewer → Implementation reviewer")).toBeTruthy();
    expect(screen.queryByText("answered → the implementer → Implementer")).toBeNull();
  });

  it("walks an implementation reviewer rejection back into the relay", () => {
    renderGraph([...walkToRejection(), started("orchestrator", "Routing the round")]);

    // the rejection goes back to the orchestrator, which decides the next
    // delegate: the routing round is the run's focus.
    expect(screen.getByRole("button", { name: /^Orchestrator — running/ })).toBeTruthy();
    expect(screen.getByText("running — round 4 · Routing the round")).toBeTruthy();
    // the verdict is spent, its card holds the rejection
    fireEvent.click(screen.getByRole("button", { name: /^Implementation reviewer — done/ }));
    expect(screen.getByText("Agent review → Rejected — routing the round")).toBeTruthy();
    // the transitions name the relay the verdict can still re-enter
    expect(screen.getByText("approved → Publish")).toBeTruthy();
    expect(screen.getByText("rejected → route back → Orchestrator")).toBeTruthy();
  });

  it("parks a plan run on the confirm card with both of its choices", () => {
    renderGraph(
      [
        started("prepare", "Preparing workspace"),
        finished("prepare", "Workspace ready"),
        started("interview", "Refining the idea"),
        finished("interview", "Plan proposed"),
        started("confirm", "Waiting for your approval"),
        interrupted("File the issues or keep refining?", {
          id: "int_2",
          kind: "plan_confirm",
          payload: { choices: ["File the issues", "Keep refining"] },
        }),
      ],
      aRun({ workflow: "plan", status: "needs_input" }),
    );

    expectOpen(/^Confirm — waiting/);
    expect(screen.getByText("file the issues → File")).toBeTruthy();
    expect(screen.getByText("keep refining → Clarify")).toBeTruthy();
  });

  it("parks a failing gate on the escalate card", () => {
    renderGraph(
      [
        ...walkToFailedChecks(),
        started("escalation", "Waiting for a decision"),
        escalated(
          "The agent did not make the checks gate pass 2 attempt(s)",
          "int_3",
          "checks",
          "Cancel the run",
        ),
      ],
      aRun({ status: "needs_input" }),
    );

    expectOpen(/^Escalate — waiting/);
    expect(
      screen.getByText("the run needs a decision from you to go on"),
    ).toBeTruthy();
    expect(screen.getByText("continue → Orchestrator")).toBeTruthy();
    // the escalation's visit is the question the human must answer
    expect(
      screen.getByText("The agent did not make the checks gate pass 2 attempt(s)"),
    ).toBeTruthy();
    // the failing gate itself stays at its failure
    expect(screen.getByRole("button", { name: /^Checks — failed/ })).toBeTruthy();
  });

  it("parks an implementation reviewer escalation on the escalate card with the rejection kept", () => {
    renderGraph(
      [
        ...walkToRejection(),
        started("escalation", "Waiting for a decision"),
        escalated(
          "The implementation reviewer rejected the change 3 time(s)",
          "int_3",
          "implementation_reviewer",
        ),
      ],
      aRun({ status: "needs_input" }),
    );

    // the decision parks on the escalate card, not the implementation reviewer's own —
    // an escalation is the whole run's pause, never one role's session.
    expectOpen(/^Escalate — waiting/);
    expect(
      screen.getByText("The implementation reviewer rejected the change 3 time(s)"),
    ).toBeTruthy();
    // the implementation reviewer's card keeps its own verdict, not the pause that
    // followed it — the same state a below-threshold rejection shows.
    const review = screen.getByRole("button", { name: /^Implementation reviewer — done/ });
    fireEvent.click(review);
    expect(
      screen.getByText("Agent review → Rejected — routing the round"),
    ).toBeTruthy();
  });

  it("parks recurring rebase conflicts on the escalate card", () => {
    renderGraph(
      [
        // a conflicted rebase emits no finish of its own — only the
        // conflict log and, once the attempts are spent, this decision
        ...walkToRebase(),
        started("escalation", "Waiting for a decision"),
        escalated("The rebase stopped with conflicts 3 attempt(s)", "int_4", "conflicts"),
      ],
      aRun({ status: "needs_input" }),
    );

    expectOpen(/^Escalate — waiting/);
    expect(
      screen.getByText("The rebase stopped with conflicts 3 attempt(s)"),
    ).toBeTruthy();
    expect(screen.getByText("continue → Orchestrator")).toBeTruthy();
    // the rebase keeps its own in-progress state; the pause belongs to the
    // decision, never to the move itself.
    expect(screen.getByRole("button", { name: /^Rebase — running/ })).toBeTruthy();
  });

  it("ends a succeeded run without implying further transitions", () => {
    renderGraph(
      [
        ...walkToReview(),
        finished("implementation_reviewer", "Approved", { approved: true }),
        started("publish", "Publishing branch"),
        finished("publish", "Pull request opened"),
        started("pr_review", "Waiting for review"),
        finished("pr_review", "Review received"),
        started("merge", "Merging"),
        finished("merge", "Merged"),
        started("done", "Finishing"),
        finished("done", "Done"),
      ],
      aRun({ status: "succeeded" }),
    );

    // nothing is in progress, so no card opens itself and the page never moves
    const headers = within(screen.getByRole("list")).getAllByRole("button");
    expect(headers).toHaveLength(16);
    expect(headers.every((button) => button.getAttribute("aria-expanded") === "false")).toBe(true);
    expect(scrollIntoView).not.toHaveBeenCalled();

    // phases the run never reached are marked as skipped, not forgotten;
    // the routing the run passed through stands done
    expect(screen.getByRole("button", { name: /^Orchestrator — done/ })).toBeTruthy();
    expect(screen.getByRole("button", { name: /^Clarify — skipped/ })).toBeTruthy();
    expect(screen.queryByText("get a fresh copy of the repository")).toBeNull();

    // opening a card reveals where the run ended, never where it could go
    fireEvent.click(screen.getByRole("button", { name: /^Commit — done/ }));
    expect(screen.getByText("The run has ended — no further transitions.")).toBeTruthy();
    expect(screen.queryByText("→ Rebase")).toBeNull();
  });

  it("focuses the phase a failed run died on, without next steps", () => {
    renderGraph(walkToFailedChecks(), aRun({ status: "failed" }));

    expectOpen(/^Checks — failed/);
    expect(screen.getByText("The run has ended — no further transitions.")).toBeTruthy();
    expect(screen.queryByText("checks pass → Quality")).toBeNull();
    expect(screen.queryByText("fails → route back → Orchestrator")).toBeNull();
  });

  it("keeps every visit of a retried phase with its round and messages", () => {
    renderGraph([
      ...walkToFailedChecks(),
      started("orchestrator", "Routing the round"),
      finished("orchestrator", "Routed to implementer"),
      started("implementer", "Implementing fixes"),
    ]);

    // the fix round is the run's focus, at round 2
    expect(screen.getByRole("button", { name: /^Implementer — running/ })).toBeTruthy();
    expect(screen.getByText("running — round 2 · Implementing fixes")).toBeTruthy();
    expect(screen.getByText("Round 1")).toBeTruthy();
    expect(screen.getByText("Implementing → Implementation ready")).toBeTruthy();
    expect(screen.getByText("Round 2")).toBeTruthy();
    expect(screen.getByText("Implementing fixes")).toBeTruthy();
    // the gate that sent the run back stays at its failure
    expect(screen.getByRole("button", { name: /^Checks — failed/ })).toBeTruthy();
  });

  it("opens and closes any phase through its disclosure control", () => {
    renderGraph(walkToCode());

    const prepare = screen.getByRole("button", { name: /^Prepare — done/ });
    expect(prepare.getAttribute("aria-expanded")).toBe("false");
    expect(screen.queryByText("get a fresh copy of the repository")).toBeNull();

    fireEvent.click(prepare);
    expect(prepare.getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("get a fresh copy of the repository")).toBeTruthy();
    // the control is wired to the region it reveals
    const panel = panelOf(prepare);
    expect(panel).toBeTruthy();
    expect(panel?.textContent).toContain("Workspace ready");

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
    expect(testerPanel?.textContent).toContain("result returns → Orchestrator");
    expect(testerPanel?.textContent).toContain("tester asks → Clarify");
    expect(testerPanel?.textContent).toContain("conflict → continue rebase → Rebase");
    expect(testerPanel?.textContent).toContain("rounds ×N → Escalate");

    // the implementer is the run's focus, so its card is already open —
    // reading it directly, no toggle.
    const implementerPanel = panelOf(
      screen.getByRole("button", { name: /^Implementer — running/ }),
    );
    expect(implementerPanel?.textContent).toContain("result returns → Orchestrator");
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
      within(qualityPanel).getByText("check the code for complexity and duplication"),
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
    renderGraph(walkToCode());

    // in this order: later assertions rely on which cards are already open
    expectAgentTransitions();
    expectGateTransitions();
    expectPublicationTransitions();
  });

  it("scrolls the focused phase into view and follows phase changes", () => {
    const base = walkToCode();
    const view = renderGraph(base);

    // the page moved to where the run stands, and that card is marked as
    // the current step
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("listitem", { current: "step" }).textContent).toContain("Implementer");

    // a live event moves the run to Commit — the page follows
    advanceToCommit(view, base);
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
    const base = walkToCode();
    const view = renderGraph(base);

    // while following, the focused phase is brought into view and no jump
    // bar is needed
    expect(scrollIntoView).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "Jump to current" })).toBeNull();

    // the reader scrolls by hand
    manualScroll("wheel");

    // a phase change now updates the cards but never moves the page
    advanceToCommit(view, base);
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
    const base = walkToCode();
    const view = renderGraph(base);

    // touch browsing disables the follow too
    manualScroll("touchmove");
    advanceToCommit(view, base);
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
