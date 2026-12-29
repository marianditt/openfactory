// Reads an interrupt's payload defensively. The payload is typed per kind,
// but rows written by an older backend can carry older shapes — the card
// reads what is there and never assumes.

import type { Interrupt } from "../lib/types";

export function fieldOf(interrupt: Interrupt, key: string): unknown {
  return (interrupt.payload as unknown as Record<string, unknown>)[key];
}

export function listField(interrupt: Interrupt, key: string): unknown[] {
  const raw = fieldOf(interrupt, key);
  return Array.isArray(raw) ? raw : [];
}

export function stringsOf(interrupt: Interrupt, key: string): string[] {
  return listField(interrupt, key).map(String);
}

export function stringField(interrupt: Interrupt, key: string): string | null {
  const raw = fieldOf(interrupt, key);
  return typeof raw === "string" ? raw : null;
}
