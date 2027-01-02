import { readFile } from 'node:fs/promises';
import { createServer, type IncomingMessage, type Server } from 'node:http';
import { isIP } from 'node:net';
import { join } from 'node:path';
import { MODELS } from './crew.ts';
import type { Engine } from './engine.ts';
import type { Run, Store } from './store.ts';

const WEB = join(import.meta.dirname, 'web');
const PAGES: Record<string, [file: string, type: string]> = {
  '/': ['index.html', 'text/html'],
  '/app.js': ['app.js', 'text/javascript'],
  '/style.css': ['style.css', 'text/css'],
};
const HEADERS = {
  'content-security-policy': "default-src 'self'; frame-ancestors 'none'",
  'x-content-type-options': 'nosniff',
  'cache-control': 'no-store',
};
const MAX_BODY = 100_000;

class Refusal extends Error {
  readonly code: number;
  constructor(code: number, message: string) {
    super(message);
    this.code = code;
  }
}

interface Reply {
  body: string | Buffer;
  type: string;
}

const json = (value: unknown): Reply => ({ body: JSON.stringify(value), type: 'application/json' });

/** Only names that an attacker cannot point at this machine, against DNS rebinding. */
export function isTrustedHost(header: string | undefined): boolean {
  const host = (header ?? '').replace(/:\d+$/, '').replace(/^\[|\]$/g, '');
  return host === 'localhost' || host.endsWith('.ts.net') || isIP(host) !== 0;
}

async function readBody(request: IncomingMessage): Promise<Record<string, unknown>> {
  // Another website cannot send this type without asking first, and this server never agrees.
  if (request.headers['content-type'] !== 'application/json') {
    throw new Refusal(415, 'Send JSON.');
  }
  let body = '';
  for await (const chunk of request) {
    body += chunk;
    if (body.length > MAX_BODY) throw new Refusal(413, 'That is too long.');
  }
  try {
    return Object(JSON.parse(body));
  } catch {
    throw new Refusal(400, 'Send valid JSON.');
  }
}

function requireText(body: Record<string, unknown>, field: string): string {
  const value = body[field];
  if (typeof value !== 'string' || !value.trim()) throw new Refusal(400, `"${field}" is missing.`);
  return value.trim();
}

export function createFactoryServer(
  store: Store,
  engine: Engine,
  stepFolder: (run: number, step: number) => string,
): Server {
  const requireRun = (id: string | undefined): Run => {
    const run = store.run(Number(id));
    if (!run) throw new Refusal(404, 'There is no such run.');
    return run;
  };

  async function read(path: string): Promise<Reply> {
    const page = PAGES[path];
    if (page)
      return { body: await readFile(join(WEB, page[0])), type: `${page[1]}; charset=utf-8` };
    if (path === '/api/runs') return json({ runs: store.runs(), models: MODELS });

    const [, runId, stepId, file] =
      /^\/api\/runs\/(\d+)(?:\/steps\/(\d+)\/(log|prompt))?$/.exec(path) ?? [];
    const run = requireRun(runId);
    const steps = store.steps(run.id);
    if (!file) return json({ run, steps });
    if (!steps.some((step) => step.id === Number(stepId))) throw new Refusal(404, 'No such step.');
    const name = file === 'log' ? 'log.txt' : join('in', 'prompt.md');
    const text = await readFile(join(stepFolder(run.id, Number(stepId)), name), 'utf8').catch(
      () => 'This step left no such record.',
    );
    return { body: text, type: 'text/plain; charset=utf-8' };
  }

  async function write(path: string, request: IncomingMessage): Promise<Reply> {
    const body = await readBody(request);
    if (path === '/api/runs') {
      const [text, lead, builder] = ['request', 'lead', 'builder'].map((f) => requireText(body, f));
      if (![lead, builder].every((id) => MODELS.some((known) => known.id === id))) {
        throw new Refusal(400, 'Choose two of the offered models.');
      }
      if (lead === builder) {
        throw new Refusal(400, 'Choose different models, so that nobody reviews their own work.');
      }
      const run = store.addRun(text as string, lead as string, builder as string);
      void engine.wake();
      return json(run);
    }
    const [, id, action] = /^\/api\/runs\/(\d+)\/(note|cancel)$/.exec(path) ?? [];
    const run = requireRun(id);
    if (action === 'cancel') {
      if (!['queued', 'working', 'waiting'].includes(run.status)) {
        throw new Refusal(409, 'The run has already ended.');
      }
      engine.cancel(run.id);
    } else {
      if (!['waiting', 'failed'].includes(run.status)) {
        throw new Refusal(409, 'The run does not wait for you.');
      }
      store.addNote(run.id, requireText(body, 'text'));
      store.setStatus(run.id, 'queued');
      void engine.wake();
    }
    return json(store.run(run.id));
  }

  return createServer(async (request, response) => {
    try {
      if (!isTrustedHost(request.headers.host)) throw new Refusal(403, 'Unknown host name.');
      const path = new URL(request.url ?? '/', 'http://factory').pathname;
      const reply = request.method === 'POST' ? await write(path, request) : await read(path);
      response.writeHead(200, { ...HEADERS, 'content-type': reply.type }).end(reply.body);
    } catch (error) {
      const refusal =
        error instanceof Refusal ? error : new Refusal(500, 'The factory has a fault.');
      if (refusal !== error) console.error(error);
      response
        .writeHead(refusal.code, { ...HEADERS, 'content-type': 'application/json' })
        .end(JSON.stringify({ error: refusal.message }));
    }
  });
}
