import { spawn } from 'node:child_process';
import { IMAGE, LIMITS, signIn } from './sandbox.ts';

/** Signs in to an agent program inside the sandbox, so the factory never sees the account. */
const program = process.argv[2];
if (program !== 'claude' && program !== 'opencode') throw new Error('Name claude or opencode.');

const container = ['run', '--rm', '-it', ...LIMITS, '--volume', signIn(program), IMAGE];
spawn('docker', [...container, program, 'auth', 'login'], { stdio: 'inherit' }).on(
  'exit',
  (code) => {
    process.exitCode = code ?? 1;
  },
);
