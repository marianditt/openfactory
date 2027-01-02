import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { Engine } from '../engine.ts';
import { Store } from '../store.ts';
import { ContainerWorkshop } from '../workshop.ts';

const git = (cwd: string, ...args: string[]) =>
  execFileSync('git', ['-c', 'user.name=T', '-c', 'user.email=t@t.invalid', ...args], {
    cwd,
    encoding: 'utf8',
  }).trim();

test('AC-9 a request becomes a reviewed pull request', async (context) => {
  const folder = await mkdtemp(join(tmpdir(), 'openfactory-run-'));
  context.after(() => rm(folder, { recursive: true }));

  // Stand-ins come first in the path, so no AI, container or GitHub account is ever used.
  const programs = join(folder, 'bin');
  await mkdir(programs);
  for (const name of ['docker', 'gh']) {
    const standIn = join(import.meta.dirname, 'stand-ins', `${name}.ts`);
    await writeFile(
      join(programs, name),
      `#!/bin/sh\nexec "${process.execPath}" "${standIn}" "$@"\n`,
      { mode: 0o755 },
    );
  }
  const origin = join(folder, 'github', 'owner', 'product.git');
  const pullRequest = join(folder, 'pull-request.json');
  Object.assign(process.env, {
    PATH: `${programs}:${process.env.PATH}`,
    PULL_REQUEST: pullRequest,
    GIT_CONFIG_COUNT: '1',
    GIT_CONFIG_KEY_0: `url.${join(folder, 'github')}/.insteadOf`,
    GIT_CONFIG_VALUE_0: 'https://github.com/',
  });
  await mkdir(origin, { recursive: true });
  git(origin, 'init', '--quiet', '--initial-branch=main');
  git(origin, 'commit', '--quiet', '--allow-empty', '-m', 'feat: start');
  const before = git(origin, 'rev-parse', 'main');

  const store = new Store(':memory:');
  const workshop = new ContainerWorkshop(join(folder, 'data'), 'owner/product');
  const engine = new Engine(store, workshop, { deadline: 30_000, grace: 1000 });
  const { id } = store.addRun('Greet me', 'claude/opus', 'opencode/hy4-flash-free');
  await engine.wake();

  const steps = store.steps(id).map(({ kind, status, text }) => ({ kind, status, text }));
  assert.deepEqual(
    steps.map(({ kind, status }) => `${kind} ${status}`),
    [
      ...['plan passed', 'build passed', 'check passed', 'review rejected'],
      ...['build passed', 'check passed', 'review passed', 'publish passed'],
    ],
    JSON.stringify(steps, null, 2),
  );
  assert.equal(store.run(id)?.status, 'done');
  assert.equal(steps.at(-1)?.text, 'https://github.example/pull/1');

  const request: string[] = JSON.parse(await readFile(pullRequest, 'utf8'));
  const option = (name: string) => request[request.indexOf(name) + 1] ?? '';
  assert.equal(option('--title'), 'feat: greet the user');
  assert.match(option('--body'), /Greet me.*Corrected the greeting.*The greeting is right/s);
  const branch = option('--head');
  assert.equal(git(origin, 'show', `${branch}:greeting.txt`), 'Hello');
  assert.equal(git(origin, 'log', '--format=%s', `main..${branch}`), 'feat: greet the user');
  assert.equal(git(origin, 'rev-parse', 'main'), before);
});
