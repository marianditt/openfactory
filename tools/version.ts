/**
 * Derives versions from commits.
 *   node tools/version.ts               prints the version to release, or nothing if it already is
 *   node tools/version.ts check <base>  verifies the titles of the commits since <base>
 */
import { execFileSync } from 'node:child_process';
import { changeOf, isConventional } from '../apps/factory/commit.ts';

export function nextVersion(last: string, messages: string[]): string {
  const [major = 0, minor = 0, patch = 0] = last.replace(/^v/, '').split('.').map(Number);
  const changes = messages.map(changeOf);
  if (changes.includes('major')) return `${major + 1}.0.0`;
  if (changes.includes('minor')) return `${major}.${minor + 1}.0`;
  return `${major}.${minor}.${patch + 1}`;
}

/** The version that the checked-out commit must get, or nothing if a release contains it. */
export function versionToRelease(folder: string): string | undefined {
  const git = (...args: string[]) =>
    execFileSync('git', ['-C', folder, ...args], { encoding: 'utf8' }).trim();
  if (git('tag', '--list', 'v*', '--contains', 'HEAD')) return undefined;
  const tags = git('tag', '--list', 'v*', '--merged', 'HEAD', '--sort=-version:refname');
  const last = tags.split('\n')[0];
  if (!last) throw new Error('There is no earlier release to count from.');
  return nextVersion(
    last,
    git('log', '--format=%B%x00', `${last}..HEAD`).split(/\0\n?/).slice(0, -1),
  );
}

if (import.meta.main) {
  const [command, base] = process.argv.slice(2);
  if (command === 'check') {
    const range = ['log', '--no-merges', '--format=%s', `${base}..HEAD`];
    const titles = execFileSync('git', range, { encoding: 'utf8' }).split('\n').filter(Boolean);
    const wrong = titles.filter((title) => !isConventional(title));
    for (const title of wrong) console.error(`Not a Conventional Commit: ${title}`);
    console.log(`${titles.length} commits checked, ${wrong.length} problems`);
    process.exitCode = wrong.length ? 1 : 0;
  } else {
    console.log(versionToRelease('.') ?? '');
  }
}
