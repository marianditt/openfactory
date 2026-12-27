import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { KindBadge, StatusBadge, StatusDot } from "./StatusBadge";
import type { InterruptKind, RunStatus } from "../lib/types";

describe("StatusBadge", () => {
  it.each([
    ["queued", "Queued"],
    ["running", "Running"],
    ["needs_input", "Needs input"],
    ["succeeded", "Succeeded"],
    ["failed", "Failed"],
    ["cancelled", "Cancelled"],
  ] as [RunStatus, string][])("labels a %s run as %s", (status, label) => {
    render(<StatusBadge status={status} />);
    expect(screen.getByText(label)).toBeTruthy();
  });

  it("spins its icon only while the run is in flight", () => {
    const { container: running } = render(<StatusBadge status="running" />);
    const runningIcon = running.querySelector("svg")!;
    expect(runningIcon.getAttribute("class")).toContain("animate-spin");

    const { container: done } = render(<StatusBadge status="succeeded" />);
    const doneIcon = done.querySelector("svg")!;
    expect(doneIcon.getAttribute("class")).not.toContain("animate-spin");
  });
});

describe("StatusDot", () => {
  it("pulses only while the run is in flight", () => {
    const { container: running } = render(<StatusDot status="running" />);
    expect(running.querySelector(".animate-ping")).toBeTruthy();

    const { container: idle } = render(<StatusDot status="queued" />);
    expect(idle.querySelector(".animate-ping")).toBeNull();
  });
});

describe("KindBadge", () => {
  it.each([
    ["agent_question", "Question"],
    ["clarify", "Question"],
    ["escalation", "Your decision"],
    ["plan_confirm", "Your plan"],
    ["pr_review", "Your review"],
    ["blocked", "AI account"],
  ] as [InterruptKind, string][])("labels a %s as %s", (kind, label) => {
    render(<KindBadge kind={kind} />);
    expect(screen.getByText(label)).toBeTruthy();
  });
});
