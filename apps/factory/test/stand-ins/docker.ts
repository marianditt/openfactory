/** Plays Docker: runs the scripted agent in place of a container, and lets every check pass. */
import { execFileSync } from 'node:child_process';
import { join } from 'node:path';

const args = process.argv.slice(2);
const folders = new Map(
  args
    .filter((_, index) => args[index - 1] === '--volume')
    .map((volume) => volume.split(':'))
    .map(([host = '', inside = '']) => [inside, host]),
);
const script = args.at(-1) ?? '';
if (/^(claude|opencode) /.test(script)) {
  const places = ['/work', '/in', '/out'].map((inside) => folders.get(inside) ?? '');
  execFileSync(process.execPath, [join(import.meta.dirname, 'agent.ts'), ...places]);
}
