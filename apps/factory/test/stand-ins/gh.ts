/** Plays GitHub's program: remembers the pull request that it is asked to create. */
import { existsSync, writeFileSync } from 'node:fs';

const file = process.env.PULL_REQUEST ?? '';
const args = process.argv.slice(2);
if (args[1] === 'create') writeFileSync(file, JSON.stringify(args));
if (existsSync(file)) console.log('https://github.example/pull/1');
