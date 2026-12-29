import { vi } from "vitest";

const findings = ["src/first.py", "src/second.py"].map((file, index) => ({
  rule: "complexity",
  file,
  line: 1,
  fingerprint: `print-${index}`,
  message: `Too complex: ${file}`,
}));

/** A quality gate escalation carrying two findings. */
export function aQualityEscalation<T>(overrides: Partial<T> = {}): T {
  return {
    id: "int_quality",
    run_id: "run_1",
    kind: "escalation",
    title: "Quality gate keeps failing",
    body: "The change did not pass the quality gate.",
    payload: { origin: "quality", choices: ["Continue", "Cancel"], destructive: ["Cancel"], findings },
    status: "pending",
    response: null,
    prompt: null,
    created_at: "2026-01-01T12:00:00Z",
    answered_at: null,
    ...overrides,
  } as T;
}

/** Stub the network; returns the bodies posted to a respond endpoint. */
export function recordResponses(): () => unknown[] {
  const fetched = vi.fn((_url: unknown, _init?: { body?: unknown }) =>
    Promise.resolve(
      new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } }),
    ),
  );
  vi.stubGlobal("fetch", fetched);
  return () =>
    fetched.mock.calls
      .filter(([url]) => String(url).includes("/interrupts/int_quality/respond"))
      .map(([, init]) => JSON.parse(String(init?.body)) as unknown);
}
