import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Interrupt } from "../lib/types";
import { InterruptPanel } from "./InterruptPanel";

// The panel's only network surface is the respond call; every test answers
// through it, so the module is replaced at this single seam. The seam is a
// vi.fn so tests can clear it, script refusals, and assert its calls.
vi.mock("../lib/api", () => ({
  api: {
    respond: vi.fn(() => Promise.resolve({}) as unknown as Promise<Interrupt>),
  },
}));

import { api } from "../lib/api";

const respond = vi.mocked(api.respond);

/** A pending interrupt with everything the panel renders, ready for overrides. */
function anInterrupt(overrides: Partial<Interrupt> = {}): Interrupt {
  return {
    id: "int_1",
    run_id: "run_1",
    kind: "agent_question",
    title: "Should the report write to stdout?",
    body: "The agent needs a clarification.",
    payload: {},
    status: "pending",
    response: null,
    prompt: null,
    created_at: new Date().toISOString(),
    answered_at: null,
    ...overrides,
  };
}

/** A PR review holding choice buttons, a destructive marking, and a link. */
function aPrReview(overrides: Partial<Interrupt> = {}): Interrupt {
  return anInterrupt({
    id: "int_review",
    kind: "pr_review",
    title: "Review pull request #9",
    body: "Approve or reject.",
    payload: {
      choices: ["Approve and merge", "Reject and close"],
      destructive: ["Reject and close"],
      pr_url: "https://example.test/pull/9",
      pr_number: 9,
    },
    ...overrides,
  });
}

it("says before sending who will not read a mention", () => {
  const plan = anInterrupt({
    kind: "plan_confirm",
    payload: {
      goal: "Show statistics",
      repo: null,
      issues: [],
      choices: ["File the issues"],
      destructive: [],
      agents: ["planner", "plan_reviewer"],
    },
  });
  renderPanel([aPrReview(), plan]);
  const [review, confirm] = screen.getAllByLabelText("Remark");
  fireEvent.change(review, { target: { value: "@tester thanks" } });
  expect(screen.getByRole("status").textContent).toMatch(/tester has no more steps/);
  fireEvent.change(review, { target: { value: "Thanks" } });
  expect(screen.queryByRole("status")).toBeNull();
  fireEvent.change(confirm, { target: { value: "@planner fewer steps" } });
  expect(screen.getByRole("status").textContent).toMatch(/only when you keep refining/);
});

function renderPanel(interrupts: Interrupt[], scope: "run" | "inbox" = "run") {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <InterruptPanel interrupts={interrupts} scope={scope} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

/** A plan confirmation proposing the given issues. */
function aPlanConfirm(issues: { title: string; body: string }[]): Interrupt {
  return anInterrupt({
    id: "int_plan",
    kind: "plan_confirm",
    title: "Confirm the issue plan",
    body: "The planner proposes issues.",
    payload: { choices: ["File the issues", "Keep refining"], destructive: [], goal: "Reporting", repo: "owner/repo", issues },
  });
}

/** A failing gate's decision. */
function anEscalation(): Interrupt {
  return anInterrupt({
    id: "int_escalation",
    kind: "escalation",
    title: "QA gate keeps failing",
    body: "The agent did not make the checks gate pass 2 attempt(s).",
    payload: { origin: "checks", choices: ["Continue", "Cancel"], destructive: ["Cancel"] },
  });
}

/** The collapsible entries of the proposed issues, found by their numbered summary. */
function issueSummaries(container: HTMLElement): HTMLElement[] {
  return Array.from(container.querySelectorAll("summary")).filter((summary) =>
    /^\d+\./.test(summary.textContent?.trim() ?? ""),
  );
}

/** Rendered and not tucked inside a closed disclosure. */
function isShown(text: string): boolean {
  const element = screen.queryByText(text);
  return element !== null && element.closest("details:not([open])") === null;
}

describe("InterruptPanel", () => {
  beforeEach(() => {
    respond.mockClear();
  });

  it("renders only pending interrupts and counts them", () => {
    // given one pending and one already answered interrupt
    renderPanel([
      anInterrupt({ title: "Should we shard the store?" }),
      anInterrupt({ id: "int_done", status: "answered", title: "Already answered" }),
    ]);

    // then only the pending one is shown, with its count
    expect(screen.getByText("Should we shard the store?")).toBeTruthy();
    expect(screen.queryByText("Already answered")).toBeNull();
    expect(screen.getByText("1 pending")).toBeTruthy();
  });

  it("shows an empty state when nothing needs input", () => {
    // given a run with no pending interrupts
    renderPanel([]);

    // then the panel says so
    expect(screen.getByText("Nothing needs your input.")).toBeTruthy();
    expect(screen.getByText("0 pending")).toBeTruthy();
  });

  it("answers an agent question with free text", async () => {
    // given a pending agent question
    renderPanel([anInterrupt()]);
    const answer = screen.getByPlaceholderText("Answer the agent…");
    const send = screen.getByRole("button", { name: "Send answer" });

    // then sending is disabled until the user writes something
    expect(send.hasAttribute("disabled")).toBe(true);

    // when the user types an answer and sends it
    fireEvent.change(answer, { target: { value: "Yes — write it to stdout." } });
    fireEvent.click(send);

    // then the answer is posted to the run's interrupt
    await waitFor(() =>
      expect(respond).toHaveBeenCalledWith("run_1", "int_1", "Yes — write it to stdout.", undefined, undefined),
    );
  });

  it("names the asking agent in plain words", () => {
    renderPanel([
      anInterrupt({ kind: "clarify", payload: { agent: "implementation_reviewer", return_to: "implementation_reviewer" } }),
    ]);

    expect(screen.getByPlaceholderText("Answer the implementation reviewer…")).toBeTruthy();
  });

  it("answers a role-tagged clarification with free text, addressed to its asker", async () => {
    // given a pending clarify from the orchestrator — no choice buttons,
    // just the orchestrator's own question
    renderPanel([
      anInterrupt({
        id: "int_clarify",
        kind: "clarify",
        title: "The orchestrator needs a clarification",
        body: "Which delegate should resolve this?",
        payload: { agent: "orchestrator", return_to: "orchestrator" },
      }),
    ]);

    // then the input says who the human is answering
    const answer = screen.getByPlaceholderText("Answer the orchestrator…");
    expect(screen.queryByRole("button", { name: /Continue|Cancel/ })).toBeNull();

    // when the human answers the orchestrator directly
    fireEvent.change(answer, { target: { value: "Target the demo module." } });
    fireEvent.click(screen.getByRole("button", { name: "Send answer" }));

    // then the free-text answer is posted to the run's interrupt
    await waitFor(() =>
      expect(respond).toHaveBeenCalledWith("run_1", "int_clarify", "Target the demo module.", undefined, undefined),
    );
  });

  it("answers a PR review only through its defined choices", async () => {
    // given a pending PR review
    renderPanel([aPrReview()]);

    // then every offered choice is a button, and no answer box is offered
    expect(screen.getByRole("button", { name: "Approve and merge" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Reject and close" })).toBeTruthy();
    expect(screen.queryByPlaceholderText("Answer the agent…")).toBeNull();

    // and the backend's destructive marking is what styles the danger button
    const reject = screen.getByRole("button", { name: "Reject and close" });
    const approve = screen.getByRole("button", { name: "Approve and merge" });
    expect(reject.className).toContain("border-rose-500/35");
    expect(approve.className).not.toContain("border-rose-500/35");

    // when the reviewer approves
    fireEvent.click(approve);

    // then the exact choice is posted, never free text
    await waitFor(() =>
      expect(respond).toHaveBeenCalledWith("run_1", "int_review", "Approve and merge", undefined, undefined),
    );
  });

  it("carries the escalation's remark beside the choice", async () => {
    // given a pending escalation that advertises the note field
    renderPanel([anEscalation()]);

    // then the choice buttons are offered beside the remark field
    expect(screen.getByRole("button", { name: "Continue" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeTruthy();
    const note = screen.getByRole("textbox", { name: "Remark" });

    // when the human continues with a note
    fireEvent.change(note, { target: { value: "Delegate the fix to the tester." } });
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    // then the exact choice is posted with the note riding beside it
    await waitFor(() =>
      expect(respond).toHaveBeenCalledWith(
        "run_1",
        "int_escalation",
        "Continue",
        "Delegate the fix to the tester.",
        undefined,
      ),
    );
  });

  it.each([
    [aPrReview(), "Approve and merge", /comment on the pull request.*does not change the code/],
    [aPlanConfirm([]), "File the issues", /every issue you file/],
    [
      anInterrupt({ kind: "blocked", payload: { agent: "tester", retry_at: null, choices: ["Continue", "Cancel"], destructive: ["Cancel"] } }),
      "Cancel",
      /next agent/,
    ],
  ])("takes a remark beside every decision and says where it goes (%#)", async (interrupt, choice, hint) => {
    renderPanel([interrupt]);

    expect(screen.getByText(hint)).toBeTruthy();
    fireEvent.change(screen.getByRole("textbox", { name: "Remark" }), { target: { value: " Watch the names. " } });
    fireEvent.click(screen.getByRole("button", { name: choice }));

    await waitFor(() =>
      expect(respond).toHaveBeenCalledWith("run_1", interrupt.id, choice, "Watch the names.", undefined),
    );
  });

  it("offers no separate remark where the answer is free text", () => {
    renderPanel([anInterrupt()]);
    expect(screen.queryByRole("textbox", { name: "Remark" })).toBeNull();
  });

  it("posts an escalation choice without a note as a plain choice", async () => {
    // given the same escalation, answered without writing a note
    renderPanel([anEscalation()]);

    fireEvent.click(screen.getByRole("button", { name: "Continue" }));

    // then the call carries no note argument at all
    await waitFor(() =>
      expect(respond).toHaveBeenCalledWith("run_1", "int_escalation", "Continue", undefined, undefined),
    );
  });

  it("lists the proposed issues numbered and in order", () => {
    // given titles whose order differs from their alphabetical order
    const { container } = renderPanel([
      aPlanConfirm([
        { title: "Add the report module", body: "First body." },
        { title: "Expose the report command", body: "Second body." },
        { title: "Document the report", body: "Third body." },
      ]),
    ]);

    expect(issueSummaries(container).map((summary) => summary.textContent?.trim())).toEqual([
      "1. Add the report module",
      "2. Expose the report command",
      "3. Document the report",
    ]);
  });

  it("reveals each proposed issue's own body only once it is opened", () => {
    const { container } = renderPanel([
      aPlanConfirm([
        { title: "Add the report module", body: "Adds the describe function." },
        { title: "Expose the report command", body: "Wires up the report command." },
      ]),
    ]);
    const [first, second] = issueSummaries(container);

    expect(isShown("Adds the describe function.")).toBe(false);
    expect(isShown("Wires up the report command.")).toBe(false);

    fireEvent.click(first);
    expect(isShown("Adds the describe function.")).toBe(true);
    expect(isShown("Wires up the report command.")).toBe(false);

    fireEvent.click(second);
    expect(isShown("Wires up the report command.")).toBe(true);
  });

  it("renders an opened issue body as formatted Markdown", () => {
    const body = [
      "## Plan",
      "",
      "The whole plan.",
      "",
      "## Scope",
      "",
      "- describe() returns the summary",
      "- the command exits cleanly",
      "",
      "## Out of scope",
      "",
      "Run `make report` elsewhere.",
      "",
      "## Dependencies",
      "",
      "None.",
    ].join("\n");
    const { container } = renderPanel([aPlanConfirm([{ title: "Add the report module", body }])]);
    const [summary] = issueSummaries(container);

    fireEvent.click(summary);

    const entry = within(summary.closest("details") as HTMLElement);
    for (const name of ["Plan", "Scope", "Out of scope", "Dependencies"]) {
      expect(entry.getByRole("heading", { name })).toBeTruthy();
    }
    expect(
      within(entry.getByRole("list"))
        .getAllByRole("listitem")
        .map((item) => item.textContent?.trim()),
    ).toEqual(["describe() returns the summary", "the command exits cleanly"]);
    expect(entry.getByText("make report").tagName).toBe("CODE");
  });

  it("links to the pull request under review", () => {
    // given a pending PR review with its pull request
    renderPanel([aPrReview()]);

    // then the review links out to the PR
    expect(screen.getByRole("link", { name: /PR #9/ }).getAttribute("href")).toBe(
      "https://example.test/pull/9",
    );
  });

  it("links back to the run from the inbox scope", () => {
    // given the inbox view of a pending interrupt
    renderPanel([anInterrupt()], "inbox");

    // then the card links to its run
    const link = screen.getByRole("link", { name: /run 1/ });
    expect(link.getAttribute("href")).toBe("/runs/run_1");
  });

  it("shows the empty inbox state across runs", () => {
    renderPanel([], "inbox");

    expect(screen.getByText("No pending questions across runs.")).toBeTruthy();
  });

  it("surfaces a refused response to the user", async () => {
    // given a PR review whose response the backend refuses
    respond.mockImplementationOnce(() =>
      Promise.reject(new Error("Respond with one of the defined choices.")),
    );
    renderPanel([aPrReview()]);

    // when the reviewer picks a choice anyway
    fireEvent.click(screen.getByRole("button", { name: "Reject and close" }));

    // then the refusal reaches the user instead of failing silently
    await waitFor(() =>
      expect(screen.getByText("Respond with one of the defined choices.")).toBeTruthy(),
    );
  });

  it("says when a used-up AI account works again, and how to go on sooner", async () => {
    const retryAt = new Date(Date.now() + 60_000).toISOString();
    renderPanel([
      anInterrupt({
        kind: "blocked",
        title: "Waiting for an AI account",
        payload: { agent: "tester", retry_at: retryAt, choices: ["Continue", "Cancel"], destructive: ["Cancel"] },
      }),
    ]);

    expect(screen.getByText(/It works again (at|on) /)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Connect another AI account" }).getAttribute("href")).toBe("/settings/accounts");
    fireEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(respond).toHaveBeenCalledWith("run_1", "int_1", "Continue", undefined, undefined));
  });

  it("sends the user to the accounts when only a new sign-in helps", () => {
    renderPanel([
      anInterrupt({ kind: "blocked", payload: { agent: "tester", retry_at: null, choices: ["Continue"], destructive: [] } }),
    ]);

    expect(screen.queryByText(/works again/)).toBeNull();
    expect(screen.getByRole("link", { name: "Open AI accounts" })).toBeTruthy();
  });
});
