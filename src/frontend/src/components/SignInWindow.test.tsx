import { act, fireEvent, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { SignInState } from "../lib/types";
import { anAccount, renderApp } from "../test/data";
import SignInWindow from "./SignInWindow";

// The terminal draws on a canvas, which the test browser does not have.
const terminal = vi.hoisted(() => ({ written: [] as Uint8Array[], type: (_: string): void => undefined }));
vi.mock("@xterm/xterm", () => ({
  Terminal: class {
    cols = 80;
    rows = 24;
    loadAddon = vi.fn();
    open = vi.fn();
    focus = vi.fn();
    dispose = vi.fn();
    attachCustomKeyEventHandler = vi.fn();
    write = (data: Uint8Array) => terminal.written.push(data);
    onData = (listener: (input: string) => void) => {
      terminal.type = listener;
    };
  },
}));
vi.mock("@xterm/addon-fit", () => ({ FitAddon: class { fit = vi.fn(); } }));
vi.mock("@xterm/addon-web-links", () => ({ WebLinksAddon: vi.fn() }));

class FakeSocket {
  static OPEN = 1;
  static all: FakeSocket[] = [];
  readyState = 1;
  sent: unknown[] = [];
  onmessage?: (event: { data: string | ArrayBuffer }) => void;
  onclose?: () => void;
  close = vi.fn();
  constructor(readonly url: string) {
    FakeSocket.all.push(this);
  }
  send(message: string) {
    this.sent.push(JSON.parse(message));
  }
  report(progress: SignInState) {
    act(() => this.onmessage?.({ data: JSON.stringify(progress) }));
  }
}

const onConnected = vi.fn();
const onClose = vi.fn();
const open = () => {
  const view = renderApp(<SignInWindow account={anAccount()} onConnected={onConnected} onClose={onClose} />);
  return { view, socket: FakeSocket.all[0] };
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("WebSocket", FakeSocket);
  FakeSocket.all = [];
  terminal.written = [];
});

describe("SignInWindow", () => {
  it("passes the sign-in through and reports the connected account", () => {
    const { socket } = open();
    expect(socket.url).toBe(`ws://${location.host}/api/accounts/first/login?method=Subscription`);

    socket.report({ state: "ready" });
    terminal.type("y");
    expect(socket.sent).toEqual([{ columns: 80, rows: 24 }, { input: "y" }]);
    act(() => socket.onmessage?.({ data: new Uint8Array([104, 105]).buffer }));
    expect(terminal.written).toEqual([new Uint8Array([104, 105])]);

    socket.report({ state: "connected" });
    expect(onConnected).toHaveBeenCalledOnce();
    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(onClose).toHaveBeenCalledOnce();
  });

  it("asks how to sign in when there is a choice", () => {
    renderApp(
      <SignInWindow
        account={anAccount({ login_methods: ["Subscription", "Pay as you go"] })}
        onConnected={onConnected}
        onClose={onClose}
      />,
    );
    expect(FakeSocket.all).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Pay as you go" }));
    expect(new URL(FakeSocket.all[0].url).searchParams.get("method")).toBe("Pay as you go");
  });

  it("explains a failure and starts over", () => {
    const { socket } = open();
    socket.report({ state: "failed", message: "Docker is not running." });
    expect(screen.getByRole("alert").textContent).toBe("Docker is not running.");

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(socket.close).toHaveBeenCalled();
    expect(FakeSocket.all).toHaveLength(2);
  });

  it("notices a lost connection, but not its own closing", () => {
    const { socket, view } = open();
    act(() => socket.onclose?.());
    expect(screen.getByRole("alert").textContent).toContain("connection to the factory was lost");
    view.unmount();
    expect(socket.close).toHaveBeenCalled();
    expect(onConnected).not.toHaveBeenCalled();
  });
});
