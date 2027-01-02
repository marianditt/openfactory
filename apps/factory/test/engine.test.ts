import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Engine, type Workshop } from '../engine.ts';
import { MAX_FAILURES, MAX_REJECTIONS, type StepKind } from '../flow.ts';
import { type Result, Store } from '../store.ts';

const LIMITS = { deadline: 20, grace: 5 };
const passed: Result = { status: 'passed', text: 'ok', title: 'Title' };
const never = new Promise<Result>(() => {});

/** A crew that follows a script instead of a model. */
function factory(script: (kind: StepKind, stop: AbortSignal) => Result | Promise<Result>) {
  const store = new Store(':memory:');
  const workshop: Workshop = {
    perform: async (kind, _run, _steps, _id, stop) => script(kind, stop),
  };
  const engine = new Engine(store, workshop, LIMITS);
  const add = () => store.addRun('Request', 'lead', 'builder').id;
  const kinds = (run: number) => store.steps(run).map((step) => step.kind);
  return { store, engine, add, kinds };
}

/** Repeatable random numbers (mulberry32), so a failure can be reproduced from its seed. */
function random(seed: number): () => number {
  let state = seed;
  return () => {
    state = (state + 0x6d2b79f5) | 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 2 ** 32;
  };
}

test('AC-1 every run ends, whatever the agents do', async () => {
  const ends = new Set<string>();
  for (let seed = 0; seed < 300; seed++) {
    const dice = random(seed);
    const { store, engine, add } = factory(() => {
      const roll = dice();
      if (roll < 0.6) return passed;
      if (roll < 0.8) return { status: 'rejected', text: 'bad' };
      if (roll < 0.85) return { status: 'question', text: 'which?' };
      if (roll < 0.99) throw new Error('crash');
      return never;
    });
    const run = add();
    await engine.start();
    const status = store.run(run)?.status ?? '';
    assert.ok(['done', 'waiting', 'failed'].includes(status), `seed ${seed}: ${status}`);
    assert.ok(store.steps(run).length <= 1 + 3 * MAX_REJECTIONS + 1 + MAX_FAILURES, `seed ${seed}`);
    ends.add(status);
  }
  assert.equal(ends.size, 3);
});

test('AC-2 a hanging step is stopped and the run goes on', async () => {
  let calls = 0;
  const { store, engine, add } = factory(() => (++calls === 1 ? never : passed));
  const run = add();
  await engine.start();
  assert.equal(store.steps(run)[0]?.status, 'failed');
  assert.match(store.steps(run)[0]?.text ?? '', /too long/);
  assert.equal(store.run(run)?.status, 'done');
});

test('AC-3 a broken step is repeated three times and then named', async () => {
  const { store, engine, add, kinds } = factory((kind) => {
    if (kind === 'build') throw new Error('crash');
    return passed;
  });
  const run = add();
  await engine.start();
  assert.deepEqual(kinds(run), ['plan', 'build', 'build', 'build']);
  assert.equal(store.run(run)?.status, 'failed');
  assert.match(store.run(run)?.reason ?? '', /"build"/);
});

test('AC-4 a restart repeats the interrupted step and keeps the finished ones', async () => {
  const { store, engine, add, kinds } = factory(() => passed);
  const run = add();
  store.setStatus(run, 'working');
  store.endStep(store.beginStep(run, 'plan'), passed);
  store.beginStep(run, 'build');
  await engine.start();
  assert.deepEqual(kinds(run), ['plan', 'build', 'build', 'check', 'review', 'publish']);
  assert.equal(store.steps(run)[1]?.status, 'interrupted');
  assert.equal(store.run(run)?.status, 'done');
});

test('AC-5 a waiting run does not block others', async () => {
  let calls = 0;
  const { store, engine, add } = factory(() =>
    ++calls === 1 ? { status: 'question', text: 'which?' } : passed,
  );
  const [first, second] = [add(), add()];
  await engine.start();
  assert.equal(store.run(first)?.status, 'waiting');
  assert.equal(store.run(second)?.status, 'done');
});

test('AC-6 a cancelled run is stopped and stays cancelled', async () => {
  const started = Promise.withResolvers<void>();
  let stopped = false;
  const { store, engine, add } = factory((_kind, stop) => {
    stop.addEventListener('abort', () => {
      stopped = true;
    });
    started.resolve();
    return never;
  });
  const run = add();
  const work = engine.start();
  await started.promise;
  engine.cancel(run);
  await work;
  assert.ok(stopped);
  assert.equal(store.run(run)?.status, 'cancelled');
  assert.equal(store.steps(run).at(-1)?.status, 'interrupted');
});

test('AC-7 work is repaired three times, and a note lets it continue', async () => {
  let strict = true;
  const { store, engine, add, kinds } = factory((kind) =>
    kind === 'review' && strict ? { status: 'rejected', text: 'bad' } : passed,
  );
  const run = add();
  await engine.start();
  assert.equal(kinds(run).filter((kind) => kind === 'build').length, 3);
  assert.equal(store.run(run)?.status, 'failed');

  strict = false;
  store.addNote(run, 'Do it differently');
  store.setStatus(run, 'queued');
  await engine.wake();
  assert.equal(store.run(run)?.status, 'done');
});

test('AC-8 a run continues with its broken step and keeps finished work', async () => {
  let broken = true;
  const { store, engine, add, kinds } = factory((kind) => {
    if (kind === 'review' && broken) throw new Error('limit reached');
    return passed;
  });
  const run = add();
  await engine.start();
  assert.equal(store.run(run)?.status, 'failed');

  broken = false;
  store.addNote(run, 'Try again');
  store.setStatus(run, 'queued');
  await engine.wake();
  assert.equal(store.run(run)?.status, 'done');
  assert.deepEqual(kinds(run).slice(-3), ['note', 'review', 'publish']);
});

test('a factory that is interrupted again and again gives up', async () => {
  const { store, engine, add } = factory(() => passed);
  const run = add();
  for (let i = 0; i < 5; i++) {
    store.beginStep(run, 'plan');
    store.recover();
  }
  await engine.start();
  assert.match(store.run(run)?.reason ?? '', /interrupted 5 times/);
});
