import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdir, mkdtemp, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import { readAnswer, readAnswerFile } from '../answer.ts';
import { command, complaint, MODELS } from '../crew.ts';
import { Repository } from '../repository.ts';
import { type Run, Store } from '../store.ts';
import { history, isForbidden, isGate, pullRequest } from '../workshop.ts';

const folder = await mkdtemp(join(tmpdir(), 'openfactory-test-'));
after(() => rm(folder, { recursive: true }));

const git = (cwd: string, ...args: string[]) =>
  execFileSync('git', ['-c', 'user.name=T', '-c', 'user.email=t@t.invalid', ...args], {
    cwd,
    encoding: 'utf8',
  }).trim();

/** A product on a local "GitHub" and a run's copy of it. */
async function checkout(name: string) {
  const origin = join(folder, `${name}-origin`);
  await mkdir(origin);
  git(origin, 'init', '--quiet', '--initial-branch=main');
  await writeFile(join(origin, 'a.txt'), 'old\n');
  git(origin, 'add', '.');
  git(origin, 'commit', '--quiet', '-m', 'First');
  const repository = new Repository(join(folder, name), origin);
  await repository.restore();
  return { origin, repository };
}

const run: Run = {
  id: 7,
  request: 'Do it',
  lead: 'claude/opus',
  builder: 'claude/sonnet',
  status: 'working',
  reason: '',
  created: '2027-01-02T00:00:00.000Z',
};

test('AC-10 the record cannot be changed', () => {
  const store = new Store(':memory:');
  const { id } = store.addRun('Request', 'lead', 'builder');
  const step = store.beginStep(id, 'plan');
  store.endStep(step, { status: 'rejected', text: 'bad' });
  assert.throws(() => store.endStep(step, { status: 'passed', text: 'good' }), /never change/);
  assert.equal(store.steps(id)[0]?.text, 'bad');
});

test('AC-11 only a usable answer counts', () => {
  const unusable: [role: 'plan' | 'build' | 'review', answer: string][] = [
    ['build', 'Done!'],
    ['build', 'null'],
    ['build', '{"outcome":"built"}'],
    ['build', '{"outcome":"approved","text":"x"}'],
    ['plan', '{"outcome":"planned","text":"x"}'],
    ['review', '{"outcome":"question","text":"x"}'],
  ];
  for (const [role, answer] of unusable) assert.throws(() => readAnswer(role, answer), answer);
  assert.equal(readAnswer('review', '{"outcome":"approved","text":"x"}').status, 'passed');
  assert.equal(readAnswer('review', '{"outcome":"rejected","text":"x"}').status, 'rejected');
  assert.equal(readAnswer('build', '{"outcome":"question","text":"x"}').status, 'question');
});

test('AC-12 an answer cannot point elsewhere', async () => {
  const real = join(folder, 'real.json');
  const link = join(folder, 'link.json');
  await writeFile(real, '{"outcome":"built","text":"x"}');
  await symlink(real, link);
  assert.equal((await readAnswerFile('build', real)).status, 'passed');
  await assert.rejects(readAnswerFile('build', link), /no answer/);
});

test('AC-13 a nested Git repository is refused', async () => {
  const { repository } = await checkout('nested');
  await mkdir(join(repository.files, 'inner'));
  git(join(repository.files, 'inner'), 'init', '--quiet');
  await assert.rejects(repository.save(), /nested Git repository/);
});

test('AC-14 workflows are off limits', () => {
  assert.ok(isForbidden('.github/workflows/check.yml'));
  assert.ok(!isForbidden('docs/.github.md'));
});

test('AC-15 a run is published as one commit, even twice', async () => {
  const { origin, repository } = await checkout('publish');
  for (const text of ['first\n', 'second\n']) {
    await writeFile(join(repository.files, 'a.txt'), text);
    await repository.save();
  }
  await repository.push('factory/run', 'Change');
  await repository.push('factory/run', 'Change');
  assert.equal(git(origin, 'rev-list', '--count', 'main..factory/run'), '1');
  assert.equal(git(origin, 'show', 'factory/run:a.txt'), 'second');
});

test('AC-16 changed quality checks are pointed out', () => {
  const gates = ['package.json', 'tools/check-docs.ts', 'apps/factory/flow.ts'].filter(isGate);
  const body = pullRequest(run, [], gates);
  assert.match(body, /Look closely[\s\S]*`package\.json`[\s\S]*`tools\/check-docs\.ts`/);
  assert.doesNotMatch(body, /flow\.ts/);
  assert.doesNotMatch(pullRequest(run, [], []), /Look closely/);
});

test('restoring discards everything since the last saved state', async () => {
  const { repository } = await checkout('restore');
  await writeFile(join(repository.files, 'b.txt'), 'saved');
  await repository.save();
  await writeFile(join(repository.files, 'c.txt'), 'unsaved');
  await repository.restore();
  assert.deepEqual(await repository.changedFiles(), ['b.txt']);
  await repository.save();
  assert.deepEqual(await repository.changedFiles(), ['b.txt']);
});

test('agents learn the request and every result, but not interruptions', () => {
  const step = { id: 1, run: 7, title: '', started: '', ended: '' };
  const text = history(run, [
    { ...step, kind: 'check', status: 'rejected', text: 'Test x fails' },
    { ...step, kind: 'build', status: 'interrupted', text: 'Stopped' },
  ]);
  assert.match(text, /Do it[\s\S]*check \(rejected\)[\s\S]*Test x fails/);
  assert.doesNotMatch(text, /Stopped/);
});

test('every model has a command for its agent program', () => {
  for (const model of MODELS) {
    const name = model.program === 'claude' ? model.id.slice('claude/'.length) : model.id;
    assert.match(command(model).join(' '), new RegExp(`^sh -c ${model.program} .*${name}`));
  }
});

test('AC-23 the reason of a failure is visible', () => {
  const start = '{"type":"step_start"}\n';
  const limit = '{"type":"error","error":{"message":"Limit reached"}}\n';
  const signIn = '{"type":"result","is_error":true,"result":"Not logged in"}\n{"half';
  assert.equal(complaint(start + limit), 'Limit reached');
  assert.equal(complaint(start + signIn), 'Not logged in');
  assert.match(complaint(start), /no reason/);
});
