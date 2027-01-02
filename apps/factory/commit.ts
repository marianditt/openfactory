/** Conventional Commits 1.0.0, with the usual types. */
const TITLE =
  /^(feat|fix|docs|refactor|perf|test|build|ci|chore|style|revert)(\([^()\s]+\))?(!)?: \S/;

export type Change = 'major' | 'minor' | 'patch';

export const isConventional = (title: string): boolean => TITLE.test(title);

/** How much a commit changes the version. Every change is released, so the least is a patch. */
export function changeOf(message: string): Change {
  const [, type, , breaking] = TITLE.exec(message) ?? [];
  if (breaking || /^BREAKING[ -]CHANGE: /m.test(message)) return 'major';
  return type === 'feat' ? 'minor' : 'patch';
}
