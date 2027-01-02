import assert from 'node:assert/strict';
import { test } from 'node:test';
import { check, type Files } from './check-docs.ts';

const CRITERION =
  '### AC-1 Works\n\n- **State:** proven\n- **Given** a\n- **When** b\n- **Then** c\n';
const ISSUE =
  '# I\n\n- **State:** refined\n- **Depends on:** nothing\n\n**Goal:** g\n\n[AC](../../requirements/r.md#ac-1-works)\n';
const sound: Record<string, string> = {
  'README.md': '[r](product/requirements/r.md) [i](product/epics/e/i.md)',
  'product/requirements/r.md': CRITERION,
  'product/epics/e/i.md': ISSUE,
  'a.test.ts': "test('AC-1 works', () => {});",
};

function problems(changes: Record<string, string>): string[] {
  const files: Files = new Map(Object.entries({ ...sound, ...changes }));
  return check(files, (path) => files.has(path));
}

test('sound documents have no problems', () => {
  assert.deepEqual(problems({}), []);
});

const defects: [name: string, changes: Record<string, string>, problem: RegExp][] = [
  ['a broken link', { 'README.md': `${sound['README.md']} [x](x.md)` }, /broken link to x\.md/],
  ['a broken anchor', { 'README.md': `${sound['README.md']} [x](#x)` }, /no heading #x/],
  ['an unreachable document', { 'lost.md': '# Lost' }, /lost\.md: no path/],
  ['a proven criterion without a test', { 'a.test.ts': '' }, /AC-1 has 0 tests/],
  ['a test of an unknown criterion', { 'b.test.ts': "test('AC-9 x', f);" }, /unknown AC-9/],
  ['an issue that mentions code', { 'product/epics/e/i.md': `${ISSUE}apps/x` }, /mention code/],
  [
    'a planned criterion with a test',
    { 'product/requirements/r.md': CRITERION.replace('proven', 'planned') },
    /is planned/,
  ],
  [
    'a refined issue without criteria',
    { 'product/epics/e/i.md': ISSUE.replace(/\[AC.*/, '') },
    /criteria are missing/,
  ],
];

for (const [name, changes, problem] of defects) {
  test(`finds ${name}`, () => {
    assert.match(problems(changes).join('\n'), problem);
  });
}
