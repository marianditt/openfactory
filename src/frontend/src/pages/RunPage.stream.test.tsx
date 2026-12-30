import { act, cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { stubRun } from "../components/apiStub.test-helper";
import { LogStream } from "../components/LogStream";
import { said } from "../components/logEvents.test-helper";
import { anEvent, aRun } from "../components/runs.test-helper";
import type { RunEvent } from "../lib/types";
import { renderRunRoute } from "./renderRunPage.test-helper";

type Listener = (message: MessageEvent<string>) => void;

/**
 * An event stream the test feeds by hand. As with server-sent events, a named
 * event reaches only the listeners of that name.
 */
class FedStream {
  static opened: FedStream[] = [];
  private listeners = new Map<string, Set<Listener>>();
  private closed = false;

  constructor() {
    FedStream.opened.push(this);
  }

  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type, (this.listeners.get(type) ?? new Set()).add(listener));
  }

  removeEventListener(type: string, listener: Listener): void {
    this.listeners.get(type)?.delete(listener);
  }

  close(): void {
    this.closed = true;
  }

  listensTo(type: string): boolean {
    return !this.closed && (this.listeners.get(type)?.size ?? 0) > 0;
  }

  deliver(event: RunEvent): void {
    if (this.closed) return;
    const message = new MessageEvent(event.type, { data: JSON.stringify(event) });
    for (const listener of this.listeners.get(event.type) ?? []) listener(message);
  }
}

const TURNS = [
  ["run.yielded", "Yielded to a run with less computing time"],
  ["run.continued", "Continuing from the last completed step"],
];

function turnEvent(type: string, message: string): RunEvent {
  return anEvent<RunEvent>(type, message);
}

function renderRunPage(): void {
  renderRunRoute(() => {
    stubRun(aRun());
    vi.stubGlobal("EventSource", FedStream);
  });
}

function deliver(event: RunEvent): void {
  act(() => {
    for (const stream of FedStream.opened) stream.deliver(event);
  });
}

async function expectShown(text: string): Promise<void> {
  await waitFor(() => expect(document.body.textContent).toContain(text));
}

describe("yield and continuation events in the run log", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    FedStream.opened = [];
  });

  it.each(TURNS)("shows the message of a %s entry", (type, message) => {
    Element.prototype.scrollIntoView = vi.fn();
    Element.prototype.scrollTo = vi.fn();
    render(<LogStream events={[turnEvent(type, message)]} connection="live" />);

    expect(document.querySelector("[data-entry-id]")?.textContent).toContain(message);
  });

  it.each(TURNS)("receives %s over the run's event stream", async (type, message) => {
    renderRunPage();
    await waitFor(() => expect(FedStream.opened.some((s) => s.listensTo("log"))).toBe(true));
    // A known event first: the stream and the log are both working.
    deliver(said<RunEvent>("Reading the repository"));
    await expectShown("Reading the repository");

    deliver(turnEvent(type, message));

    await expectShown(message);
  });
});
