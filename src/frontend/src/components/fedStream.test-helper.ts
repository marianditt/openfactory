import type { RunEvent } from "../lib/types";

type Listener = (message: MessageEvent<string>) => void;

/**
 * An event stream the test feeds by hand. As with server-sent events, a named
 * event reaches only the listeners of that name.
 */
export class FedStream {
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

  onopen: (() => void) | null = null;

  deliver(event: RunEvent): void {
    this.send(event.type, event);
  }

  send(type: string, data: unknown): void {
    if (this.closed) return;
    const message = new MessageEvent(type, { data: JSON.stringify(data) });
    for (const listener of this.listeners.get(type) ?? []) listener(message);
  }
}
