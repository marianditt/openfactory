import { fireEvent, render, screen } from "@testing-library/react";
import type { UseQueryResult } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";
import type { IssueInfo } from "../lib/types";
import { IssuePicker } from "./IssuePicker";

/** An issue with everything the picker renders, ready for per-test overrides. */
function anIssue(overrides: Partial<IssueInfo> = {}): IssueInfo {
  return {
    number: 3,
    title: "Add pagination",
    url: "https://github.test/owner/name/issues/3",
    labels: ["feature"],
    ...overrides,
  };
}

/** The query result the picker renders from, in any of its states. */
function aQuery(overrides: Partial<UseQueryResult<IssueInfo[]>> = {}) {
  return {
    data: undefined,
    error: null,
    isError: false,
    isLoading: false,
    isSuccess: false,
    ...overrides,
  } as UseQueryResult<IssueInfo[]>;
}

function renderPicker(
  issues: UseQueryResult<IssueInfo[]>,
  onPick: (issue: IssueInfo) => void = vi.fn(),
  pending = false,
) {
  return render(<IssuePicker issues={issues} pending={pending} onPick={onPick} />);
}

/** The issue number a listed row shows. */
const issueNumber = (row: HTMLElement) => row.textContent?.match(/#(\d+)/)?.[1];

describe("IssuePicker", () => {
  it("shows every open issue with its number and labels", () => {
    renderPicker(
      aQuery({
        isSuccess: true,
        data: [
          anIssue(),
          anIssue({ number: 12, title: "Stream the report API", labels: ["feature", "api"] }),
        ],
      }),
    );

    expect(screen.getByText("Add pagination")).toBeTruthy();
    expect(screen.getByText("Stream the report API")).toBeTruthy();
    expect(screen.getByText("#3")).toBeTruthy();
    expect(screen.getByText("#12")).toBeTruthy();
    expect(screen.getByText("api")).toBeTruthy();
  });

  it("lists the highest issue number first, whatever order they arrive in", () => {
    renderPicker(
      aQuery({
        isSuccess: true,
        data: [
          anIssue({ number: 12, title: "Backlog item b" }),
          anIssue({ number: 101, title: "Backlog item c" }),
          anIssue({ number: 3, title: "Backlog item a" }),
        ],
      }),
    );

    const rows = screen.getAllByRole("button", { name: /Backlog item/ });

    expect(rows.map(issueNumber)).toEqual(["101", "12", "3"]);
  });

  it("asks before an issue starts a run", () => {
    const onPick = vi.fn();
    const issue = anIssue();
    renderPicker(aQuery({ isSuccess: true, data: [issue] }), onPick);

    fireEvent.click(screen.getByRole("button", { name: /Add pagination/ }));
    expect(onPick).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(onPick).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Add pagination/ }));
    fireEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(onPick).toHaveBeenCalledWith(issue);
  });

  it("waits while the listing loads", () => {
    renderPicker(aQuery({ isLoading: true }));

    expect(screen.getByText("Loading open issues…")).toBeTruthy();
  });

  it("shows the backend's reason when the listing fails", () => {
    renderPicker(aQuery({ isError: true, error: new Error("The connected repository provider has no issues to list.") }));

    expect(
      screen.getByText("The connected repository provider has no issues to list."),
    ).toBeTruthy();
  });

  it("says when there is nothing to pick", () => {
    renderPicker(aQuery({ isSuccess: true, data: [] }));

    expect(screen.getByText("No open issues to pick.")).toBeTruthy();
  });

  it("does not dispatch while a pick is already in flight", () => {
    const onPick = vi.fn();
    renderPicker(aQuery({ isSuccess: true, data: [anIssue()] }), onPick, true);

    fireEvent.click(screen.getByRole("button", { name: /Add pagination/ }));

    expect(onPick).not.toHaveBeenCalled();
  });
});
