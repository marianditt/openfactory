import { constants } from 'node:fs';
import { open } from 'node:fs/promises';
import { isConventional } from './commit.ts';
import type { Result } from './store.ts';

export type Role = 'plan' | 'build' | 'review';

const PASSES: Record<Role, string> = { plan: 'planned', build: 'built', review: 'approved' };
const MAX_BYTES = 200_000;

/** Turns an agent's answer into a result. Anything unusable throws and so counts as a failure. */
export function readAnswer(role: Role, json: string): Result {
  const answer: unknown = JSON.parse(json);
  if (typeof answer !== 'object' || answer === null)
    throw new Error('The answer is not an object.');
  const { outcome, title, text } = answer as Record<string, unknown>;
  if (typeof text !== 'string' || !text.trim()) throw new Error('The answer has no text.');

  if (outcome === PASSES[role]) {
    if (role !== 'plan') return { status: 'passed', text };
    if (typeof title !== 'string' || !isConventional(title.trim())) {
      throw new Error('The title of the plan is not a Conventional Commit.');
    }
    return { status: 'passed', text, title: title.trim().split('\n')[0]?.slice(0, 72) ?? '' };
  }
  if (role === 'review' && outcome === 'rejected') return { status: 'rejected', text };
  if (role !== 'review' && outcome === 'question') return { status: 'question', text };
  throw new Error(`The answer has an unknown outcome: ${String(outcome)}`);
}

/** Reads the file an agent left. A link is refused, because it could point anywhere on the host. */
export async function readAnswerFile(role: Role, path: string): Promise<Result> {
  const file = await open(
    path,
    constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK,
  ).catch(() => {
    throw new Error('The agent left no answer.');
  });
  try {
    const { size } = await file.stat();
    if (size > MAX_BYTES) throw new Error('The answer is too long.');
    return readAnswer(role, await file.readFile('utf8'));
  } finally {
    await file.close();
  }
}
