import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Interrupt } from "../lib/types";
import { aQualityEscalation, recordResponses } from "./escalation.test-helper";
import { InterruptPanel } from "./InterruptPanel";

function renderEscalation() {
  const posted = recordResponses();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <InterruptPanel interrupts={[aQualityEscalation<Interrupt>()]} scope="run" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return posted;
}

function select(file: RegExp): void {
  fireEvent.click(screen.getByRole("checkbox", { name: file }));
}

function giveReason(reason: string): void {
  fireEvent.change(screen.getByRole("textbox", { name: /reason/i }), {
    target: { value: reason },
  });
}

function grantButton(): HTMLElement {
  return screen.getByRole("button", { name: /grant|exception|except/i });
}

describe("InterruptPanel quality exceptions", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  it("grants only the selected finding, with its reason, and continues", async () => {
    const posted = renderEscalation();

    select(/src\/second\.py/);
    giveReason("False positive.");
    fireEvent.change(screen.getByRole("textbox", { name: "Remark" }), { target: { value: "Split it later." } });
    fireEvent.click(grantButton());

    await waitFor(() => expect(posted()).toHaveLength(1));
    expect(posted()[0]).toMatchObject({
      response: "Continue",
      prompt: "Split it later.",
      exceptions: {
        findings: [{ rule: "complexity", file: "src/second.py", fingerprint: "print-1" }],
        reason: "False positive.",
      },
    });
    expect((posted()[0] as { exceptions: { findings: unknown[] } }).exceptions.findings).toHaveLength(1);
  });

  it.each(["", "  \n "])("does not grant with the reason %j", async (reason) => {
    const posted = renderEscalation();

    select(/src\/first\.py/);
    giveReason(reason);
    fireEvent.click(grantButton());
    // A request would be sent asynchronously; let it happen before looking.
    await new Promise((resolve) => setTimeout(resolve, 20));

    expect(posted()).toEqual([]);
  });
});
