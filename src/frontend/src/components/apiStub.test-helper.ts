import { vi } from "vitest";

export type Entry = Record<string, unknown> & { id: string };

export type Call = { method: string; path: string; repo: string | null; body: unknown };

const EXCEPTIONS = "/api/quality-exceptions";

function json(value: unknown): Response {
  const headers = { "Content-Type": "application/json" };
  return new Response(JSON.stringify(value), { status: 200, headers });
}

function stubFetch(answer: (call: Call) => unknown): Call[] {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", (input: unknown, init?: { method?: string; body?: unknown }) => {
    const url = new URL(String(input), "http://stub.test");
    const text: unknown = init?.body;
    const call = {
      method: (init?.method ?? "GET").toUpperCase(),
      path: url.pathname,
      repo: url.searchParams.get("repo"),
      body: typeof text === "string" && text ? (JSON.parse(text) as unknown) : null,
    };
    calls.push(call);
    const result = answer(call);
    return Promise.resolve(result instanceof Response ? result : json(result));
  });
  return calls;
}

/** The exceptions API, held in memory and separated by the `repo` parameter. */
export function stubExceptions(seed: Record<string, Entry[]> = {}): Call[] {
  const stored = new Map(Object.entries(seed));
  let added = 0;
  return stubFetch(({ method, path, repo, body }) => {
    if (!path.startsWith(EXCEPTIONS)) return [];
    const entries = stored.get(repo ?? "") ?? [];
    if (method === "POST") {
      added += 1;
      const created_at = "2025-03-15T12:00:00Z";
      const entry = { ...(body as object), id: `new_${added}`, created_at };
      stored.set(repo ?? "", [...entries, entry]);
      return entry;
    }
    if (method === "DELETE") {
      const id = path.slice(EXCEPTIONS.length + 1);
      stored.set(repo ?? "", entries.filter((entry) => entry.id !== id));
      return {};
    }
    // A listing that names no repository would leak every repository's entries.
    return repo === null ? [...stored.values()].flat() : entries;
  });
}

/** An event stream that never delivers anything. */
class SilentStream {
  addEventListener(): void {}
  removeEventListener(): void {}
  close(): void {}
}

function notFound(): Response {
  const headers = { "Content-Type": "application/json" };
  return new Response(JSON.stringify({ detail: "Not found" }), { status: 404, headers });
}

/** The API behind one run's page; every other collection is empty. */
export function stubRun(run: { id: string }): Call[] {
  vi.stubGlobal("EventSource", SilentStream);
  Element.prototype.scrollIntoView = vi.fn();
  Element.prototype.scrollTo = vi.fn();
  return stubFetch(({ method, path }) => {
    if (path === `/api/runs/${run.id}`) return run;
    // Cancel, retry and resume all answer with a run.
    if (method === "POST" && /\/(cancel|retry|resume-verification)$/.test(path)) return run;
    if (/^\/api\/runs\/[^/]+\/diff$/.test(path)) return { diff: "", files: [] };
    if (path.endsWith("/resume-verification")) return { eligible: false };
    // A run the quality gate reported nothing on has no report.
    if (path.endsWith("/quality-report")) return notFound();
    return [];
  });
}
