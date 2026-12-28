import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Run, RunEvent } from "../lib/types";
import { PhaseGraph } from "./PhaseGraph";

// jsdom does no layout and has no scrolling, so the timeline's one scroll
// call is stubbed here and every auto-follow behavior is asserted through
// it: what it scrolled to, when it stayed quiet, and when it resumed.
const scrollIntoView = vi.fn();

// Raw Event instances instead of fireEvent's shorthand constructors: jsdom
// does not implement every event class, and the timeline listens for the
// event name only. fireEvent still wraps the dispatch for React.
function manualScroll(kind: "wheel" | "touchmove"): void {
  fireEvent(window, new Event(kind));
}

/** A run with everything the timeline reads, ready for per-test overrides. */
function aRun(overrides: Partial<Run> = {}): Run {
  const now = new Date().toISOString();
  return {
    id: "run_1",
    status: "running",
    task: "Add a health check",
    workflow: "implement",
    repo: "owner/repo",
    issue: null,
    issue_links: [],
    branch: null,
    commit_sha: null,
    base_sha: null,
    plan: null,
    summary: null,
    error: null,
    pr_url: null,
    pr_number: null,
    pr_state: null,
    merged_sha: null,
    awaiting_interrupt_id: null,
    cancel_requested: false,
    created_at: now,
    updated_at: now,
    started_at: now,
    finished_at: now,
    ...overrides,
  };
}

let seq = 0;

function anEvent(
  type: string,
  message: string | null,
  data: Record<string, unknown> = {},
): RunEvent {
  seq += 1;
  return {
    id: seq,
    run_id: "run_1",
    seq,
    type,
    level: "info",
    message,
    data,
    created_at: "2026-12-19T12:00:00Z",
  };
}

function started(phase: string, message: string): RunEvent {
  return anEvent("phase.started", message, { phase });
}

function finished(phase: string, message: string, data: Record<string, unknown> = {}): RunEvent {
  return anEvent("phase.finished", message, { phase, ...data });
}

/** The run's first steps, ending with the implementer mid-round. */
function walkToCode(): RunEvent[] {
  return [
    started("prepare", "Preparing workspace"),
    finished("prepare", "Workspace ready"),
    started("orchestrator", "Routing the round"),
    finished("orchestrator", "Routed to tester"),
    started("tester", "Writing the tests"),
    finished("tester", "Tests ready"),
    started("orchestrator", "Routing the round"),
    finished("orchestrator", "Routed to implementer"),
    started("implementer", "Implementing"),
  ];
}

/** The implementer's result returns to the orchestrator, which commits. */
function routedToCommit(): RunEvent[] {
  return [
    finished("implementer", "Implementation ready"),
    started("orchestrator", "Routing the round"),
    finished("orchestrator", "Routed to commit"),
    started("commit", "Committing"),
  ];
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
    seq = 0;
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
    expect(screen.getByRole("button", { name: /^Interview — running/ }).getAttribute("aria-expanded")).toBe("true");
    expect(screen.getByText("the planner refines the idea with you")).toBeTruthy();
    expect(screen.getByText("plan proposed → Plan reviewer")).toBeTruthy();
    expect(screen.getByText("planner asks → Clarify")).toBeTruthy();
  });

  it("expands the active phase with hint, status, and every immediate transition", () => {
    renderGraph(walkToCode());

    expect(
      screen.getByRole("button", { name: /^Implementer — running/ }).getAttribute("aria-expanded"),
    ).toBe("true");
    // every other phase stays closed but present
    for (const name of [/^Prepare — done/, /^Clarify — pending/, /^Checks — pending/]) {
      expect(screen.getByRole("button", { name }).getAttribute("aria-expanded")).toBe("false");
    }

    expect(
      screen.getByText("writes the code, then reports back"),
    ).toBeTruthy();
    expect(screen.getByText("running — Implementing")).toBeTruthy();
    expect(screen.getByText("result returns → Orchestrator")).toBeTruthy();
    expect(screen.getByText("implementer asks → Clarify")).toBeTruthy();
    expect(screen.getByText("conflict → continue rebase → Rebase")).toBeTruthy();
    expect(screen.getByText("rounds ×N → Escalate")).toBeTruthy();
  });

  it("parks a waiting run on the clarify card, its return edge following return_to", () => {
    renderGraph(
      [
        ...walkToCode(),
        anEvent("interrupt.created", "Should the report write to stdout?", {
          interrupt: {
            id: "int_1",
            kind: "clarify",
            title: "The implementer needs a clarification",
            payload: { agent: "implementer", return_to: "implementer" },
          },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    expect(
      screen.getByRole("button", { name: /^Clarify — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
    expect(
      screen.getByText("an agent has a question — your answer goes back to whoever asked"),
    ).toBeTruthy();
    expect(screen.getByText("waiting — waiting for your answer")).toBeTruthy();
    // the implementer asked, so the card discloses the one return edge the
    // answer will actually take — never the orchestrator's.
    expect(screen.getByText("answered → the implementer → Implementer")).toBeTruthy();
    expect(screen.queryByText("answered → the orchestrator → Orchestrator")).toBeNull();
  });

  it("shows that a run waits for an AI account, not for an answer", () => {
    renderGraph(
      [
        ...walkToCode(),
        anEvent("interrupt.created", "Waiting for an AI account", {
          interrupt: { id: "int_1", kind: "blocked", payload: { agent: "implementer", retry_at: null } },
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
        anEvent("interrupt.created", "Which delegate should resolve this?", {
          interrupt: {
            id: "int_4",
            kind: "clarify",
            title: "The orchestrator needs a clarification",
            payload: { agent: "orchestrator", return_to: "orchestrator" },
          },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    expect(
      screen.getByRole("button", { name: /^Clarify — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
    expect(screen.getByText("waiting — waiting for your answer")).toBeTruthy();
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
        anEvent("interrupt.created", "Should the tests import through the package?", {
          interrupt: {
            id: "int_5",
            kind: "clarify",
            title: "The tester needs a clarification",
            payload: { agent: "tester", return_to: "tester" },
          },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    expect(
      screen.getByRole("button", { name: /^Clarify — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
    expect(screen.getByText("waiting — waiting for your answer")).toBeTruthy();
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
        ...walkToCode(),
        ...routedToCommit(),
        finished("commit", "Committed"),
        started("rebase", "Rebasing onto latest base"),
        finished("rebase", "Rebased onto the latest base"),
        started("checks", "Running checks checks (2)"),
        finished("checks", "Checks passed", { passed: true }),
        started("tests", "Running tests checks (3)"),
        finished("tests", "Tests passed", { passed: true }),
        started("implementation_reviewer", "Agent review"),
        anEvent("interrupt.created", "Should the verdict weigh the fixture's own tests?", {
          interrupt: {
            id: "int_6",
            kind: "clarify",
            title: "The implementation reviewer needs a clarification",
            payload: { agent: "implementation_reviewer", return_to: "implementation_reviewer" },
          },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    expect(
      screen.getByRole("button", { name: /^Clarify — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
    // the review round stays open while the human answers — asking is not
    // a verdict, so the run parks mid-judgment, never past it.
    expect(screen.getByRole("button", { name: /^Implementation reviewer — running/ })).toBeTruthy();
    // the answer resumes the implementation reviewer's own session at Agent Review — the
    // only return edge the card discloses.
    expect(screen.getByText("answered → the implementation reviewer → Implementation reviewer")).toBeTruthy();
    expect(screen.queryByText("answered → the implementer → Implementer")).toBeNull();
  });

  it("walks an implementation reviewer rejection back into the relay", () => {
    renderGraph([
      ...walkToCode(),
      ...routedToCommit(),
      finished("commit", "Committed"),
      started("rebase", "Rebasing onto latest base"),
      finished("rebase", "Rebased onto the latest base"),
      started("checks", "Running checks checks (2)"),
      finished("checks", "Checks passed", { passed: true }),
      started("tests", "Running tests checks (3)"),
      finished("tests", "Tests passed", { passed: true }),
      started("implementation_reviewer", "Agent review"),
      finished("implementation_reviewer", "Rejected — routing the round", {
        approved: false,
      }),
      started("orchestrator", "Routing the round"),
    ]);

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
        anEvent("interrupt.created", "File the issues or keep refining?", {
          interrupt: {
            id: "int_2",
            kind: "plan_confirm",
            payload: { choices: ["File the issues", "Keep refining"] },
          },
        }),
      ],
      aRun({ workflow: "plan", status: "needs_input" }),
    );

    expect(
      screen.getByRole("button", { name: /^Confirm — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
    expect(screen.getByText("file the issues → File")).toBeTruthy();
    expect(screen.getByText("keep refining → Clarify")).toBeTruthy();
  });

  it("parks a failing gate on the escalate card", () => {
    renderGraph(
      [
        ...walkToCode(),
        ...routedToCommit(),
        finished("commit", "Committed"),
        started("rebase", "Rebasing onto latest base"),
        finished("rebase", "Rebased onto the latest base"),
        started("checks", "Running checks checks (2)"),
        finished("checks", "Checks failed", { passed: false }),
        started("escalation", "Waiting for a decision"),
        anEvent("interrupt.created", "The agent did not make the checks gate pass 2 attempt(s)", {
          interrupt: {
            id: "int_3",
            kind: "escalation",
            payload: { origin: "checks", choices: ["Continue", "Cancel the run"] },
          },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    expect(
      screen.getByRole("button", { name: /^Escalate — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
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
        ...walkToCode(),
        ...routedToCommit(),
        finished("commit", "Committed"),
        started("rebase", "Rebasing onto latest base"),
        finished("rebase", "Rebased onto the latest base"),
        started("checks", "Running checks checks (2)"),
        finished("checks", "Checks passed", { passed: true }),
        started("tests", "Running tests checks (3)"),
        finished("tests", "Tests passed", { passed: true }),
        started("implementation_reviewer", "Agent review"),
        finished("implementation_reviewer", "Rejected — routing the round", {
          approved: false,
        }),
        started("escalation", "Waiting for a decision"),
        anEvent("interrupt.created", "The implementation reviewer rejected the change 3 time(s)", {
          interrupt: {
            id: "int_3",
            kind: "escalation",
            payload: { origin: "implementation_reviewer", choices: ["Continue", "Cancel"] },
          },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    // the decision parks on the escalate card, not the implementation reviewer's own —
    // an escalation is the whole run's pause, never one role's session.
    expect(
      screen.getByRole("button", { name: /^Escalate — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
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
        ...walkToCode(),
        ...routedToCommit(),
        finished("commit", "Committed"),
        // a conflicted rebase emits no finish of its own — only the
        // conflict log and, once the attempts are spent, this decision
        started("rebase", "Rebasing onto latest base"),
        started("escalation", "Waiting for a decision"),
        anEvent("interrupt.created", "The rebase stopped with conflicts 3 attempt(s)", {
          interrupt: {
            id: "int_4",
            kind: "escalation",
            payload: { origin: "conflicts", choices: ["Continue", "Cancel"] },
          },
        }),
      ],
      aRun({ status: "needs_input" }),
    );

    expect(
      screen.getByRole("button", { name: /^Escalate — waiting/ }).getAttribute("aria-expanded"),
    ).toBe("true");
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
        ...walkToCode(),
        ...routedToCommit(),
        finished("commit", "Committed"),
        started("rebase", "Rebasing onto latest base"),
        finished("rebase", "Rebased onto the latest base"),
        started("checks", "Running checks checks (2)"),
        finished("checks", "Checks passed", { passed: true }),
        started("tests", "Running tests checks (3)"),
        finished("tests", "Tests passed", { passed: true }),
        started("implementation_reviewer", "Agent review"),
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
    renderGraph(
      [
        ...walkToCode(),
        ...routedToCommit(),
        finished("commit", "Committed"),
        started("rebase", "Rebasing onto latest base"),
        finished("rebase", "Rebased onto the latest base"),
        started("checks", "Running checks checks (2)"),
        finished("checks", "Checks failed", { passed: false }),
      ],
      aRun({ status: "failed" }),
    );

    expect(
      screen.getByRole("button", { name: /^Checks — failed/ }).getAttribute("aria-expanded"),
    ).toBe("true");
    expect(screen.getByText("The run has ended — no further transitions.")).toBeTruthy();
    expect(screen.queryByText("checks pass → Quality")).toBeNull();
    expect(screen.queryByText("fails → route back → Orchestrator")).toBeNull();
  });

  it("keeps every visit of a retried phase with its round and messages", () => {
    renderGraph([
      ...walkToCode(),
      ...routedToCommit(),
      finished("commit", "Committed"),
      started("rebase", "Rebasing onto latest base"),
      finished("rebase", "Rebased onto the latest base"),
      started("checks", "Running checks checks (2)"),
      finished("checks", "Checks failed", { passed: false }),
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

  it("exposes every phase's transitions through its disclosure", () => {
    renderGraph(walkToCode());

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
