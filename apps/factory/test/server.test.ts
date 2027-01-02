import assert from 'node:assert/strict';
import { once } from 'node:events';
import { request as httpRequest } from 'node:http';
import type { AddressInfo } from 'node:net';
import { after, test } from 'node:test';
import { Engine, type Workshop } from '../engine.ts';
import { createFactoryServer, isTrustedHost } from '../server.ts';
import { Store } from '../store.ts';

const seen: string[][] = [];
const workshop: Workshop = {
  async perform(kind, _run, steps) {
    seen.push([kind, ...steps.filter((step) => step.kind === 'note').map((step) => step.text)]);
    const answered = steps.some((step) => step.kind === 'note');
    return answered
      ? { status: 'passed', text: 'ok', title: 'Title' }
      : { status: 'question', text: 'Blue or red?' };
  },
};
const store = new Store(':memory:');
const engine = new Engine(store, workshop, { deadline: 1000, grace: 0 });
const server = createFactoryServer(store, engine, () => '/nonexistent');
server.listen(0, '127.0.0.1');
await once(server, 'listening');
after(() => server.close());
const port = (server.address() as AddressInfo).port;
const base = `http://127.0.0.1:${port}`;

const post = (path: string, body: unknown, type = 'application/json') =>
  fetch(base + path, {
    method: 'POST',
    headers: { 'content-type': type },
    body: JSON.stringify(body),
  });
const order = { request: 'Paint it', lead: 'claude/opus', builder: 'claude/sonnet' };

test('AC-20 the same model cannot lead and build', async () => {
  const response = await post('/api/runs', { ...order, builder: order.lead });
  assert.equal(response.status, 400);
  assert.match(((await response.json()) as { error: string }).error, /different models/);
});

test('AC-21 an answer leads to a new plan that knows it', async () => {
  const { id } = (await (await post('/api/runs', order)).json()) as { id: number };
  await engine.wake();
  assert.equal(store.run(id)?.status, 'waiting');
  assert.equal((await post(`/api/runs/${id}/note`, { text: 'Blue' })).status, 200);
  await engine.wake();
  assert.equal(store.run(id)?.status, 'done');
  assert.deepEqual(seen[1], ['plan', 'Blue']);
});

test('AC-22 other websites cannot use the factory', async () => {
  assert.equal((await post('/api/runs', order, 'text/plain')).status, 415);
  const foreign = httpRequest({ port, host: '127.0.0.1', headers: { host: 'evil.example' } }).end();
  const [response] = await once(foreign, 'response');
  response.resume();
  assert.equal(response.statusCode, 403);
  assert.ok(isTrustedHost('box.tail1234.ts.net'));
  assert.ok(isTrustedHost('[::1]:4100'));
});

test('the cockpit and the records are served', async () => {
  for (const path of ['/', '/app.js', '/style.css', '/api/runs']) {
    assert.equal((await fetch(base + path)).status, 200, path);
  }
  assert.equal((await fetch(`${base}/api/runs/999`)).status, 404);
  assert.equal((await fetch(`${base}/api/unknown`)).status, 404);
});

test('an ended run accepts neither notes nor cancellation', async () => {
  const { id } = store.addRun('Done', 'a', 'b');
  store.setStatus(id, 'done');
  assert.equal((await post(`/api/runs/${id}/note`, { text: 'x' })).status, 409);
  assert.equal((await post(`/api/runs/${id}/cancel`, {})).status, 409);
});
