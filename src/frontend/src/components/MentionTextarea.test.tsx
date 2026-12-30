import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { mentionedIn } from "../lib/mentions";
import { MentionTextarea } from "./MentionTextarea";

const submit = vi.fn();

function Field() {
  const [value, setValue] = useState("");
  return (
    <MentionTextarea
      value={value}
      onChange={setValue}
      onSubmit={submit}
      agents={["orchestrator", "tester", "implementer"]}
      label="Remark"
      placeholder=""
    />
  );
}

function type(text: string): HTMLTextAreaElement {
  const field = screen.getByLabelText<HTMLTextAreaElement>("Remark");
  fireEvent.change(field, { target: { value: text, selectionStart: text.length } });
  return field;
}

const options = () => screen.queryAllByRole("option").map((option) => option.textContent);

describe("naming an agent with an @", () => {
  it("suggests the agents that fit and takes one with the keyboard", () => {
    render(<Field />);
    const field = type("Go on, @");
    expect(options()).toEqual(["@orchestrator", "@tester", "@implementer"]);
    type("Go on, @te");
    expect(options()).toEqual(["@tester"]);

    type("Go on, @");
    fireEvent.keyDown(field, { key: "ArrowDown" });
    expect(screen.getByRole("option", { selected: true }).textContent).toBe("@tester");
    fireEvent.keyDown(field, { key: "Enter" });
    expect(field.value).toBe("Go on, @tester ");
    expect(options()).toEqual([]);
    expect(submit).not.toHaveBeenCalled();
  });

  it("takes one with the mouse and keeps what stands behind it", () => {
    render(<Field />);
    const field = screen.getByLabelText<HTMLTextAreaElement>("Remark");
    fireEvent.change(field, { target: { value: "@im please", selectionStart: 3, selectionEnd: 3 } });
    fireEvent.mouseDown(screen.getByRole("option"));
    expect(field.value).toBe("@implementer please");
  });

  it("closes with Escape and stays away from addresses and other keys", () => {
    render(<Field />);
    const field = type("@t");
    fireEvent.keyDown(field, { key: "Escape" });
    expect(options()).toEqual([]);
    type("me@t");
    expect(options()).toEqual([]);
    fireEvent.keyDown(field, { key: "Enter", ctrlKey: true });
    expect(submit).toHaveBeenCalledOnce();
  });

  it("reads names as the factory does", () => {
    expect(mentionedIn("@Tester, @plan-reviewer and `@planner` or me@tester")).toEqual([
      "tester",
      "plan_reviewer",
    ]);
  });
});
