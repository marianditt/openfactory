import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { test } from 'node:test';
import { isConventional } from '../apps/factory/commit.ts';
import { nextVersion, versionToRelease } from './version.ts';

test('AC-47 the version says how much changed', () => {
  assert.equal(nextVersion('v0.0.0', ['fix: a']), '0.0.1');
  assert.equal(nextVersion('v0.3.9', ['fix: a', 'feat(cockpit): b', 'docs: c']), '0.4.0');
  assert.equal(nextVersion('v0.9.1', ['feat!: a', 'feat: b']), '1.0.0');
  assert.equal(nextVersion('v1.2.3', ['fix: a\n\nBREAKING CHANGE: b']), '2.0.0');
  assert.equal(nextVersion('v1.2.9', ['docs: a']), '1.2.10');
  assert.equal(nextVersion('v1.2.3', ['Something without a type']), '1.2.4');
});

test('a commit is released once, and counts from the highest earlier release', (context) => {
  const folder = mkdtempSync(join(tmpdir(), 'openfactory-version-'));
  context.after(() => rmSync(folder, { recursive: true }));
  const git = (...args: string[]) =>
    execFileSync('git', [
      '-C',
      folder,
      '-c',
      'user.name=T',
      '-c',
      'user.email=t@t.invalid',
      ...args,
    ]);
  const commit = (message: string) => git('commit', '--quiet', '--allow-empty', '-m', message);
  git('init', '--quiet');
  commit('feat: start');
  assert.throws(() => versionToRelease(folder), /no earlier release/);
  git('tag', 'v0.9.0');
  commit('fix: a');
  git('tag', 'v0.10.0');
  assert.equal(versionToRelease(folder), undefined);
  commit('feat: b\n\nWith a body');
  commit('fix: c');
  assert.equal(versionToRelease(folder), '0.11.0');
  git('tag', 'v0.11.0');
  git('checkout', '--quiet', 'HEAD~1');
  assert.equal(versionToRelease(folder), undefined);
});

test('only Conventional Commits are accepted', () => {
  for (const title of ['feat: a', 'fix(cockpit)!: b', 'chore: c']) assert.ok(isConventional(title));
  for (const title of ['Add a', 'feat:a', 'feature: a', 'feat : a', 'feat: ']) {
    assert.equal(isConventional(title), false, title);
  }
});
