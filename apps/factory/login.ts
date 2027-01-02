import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { IMAGE, LIMITS, signIn } from './sandbox.ts';

/** Signs in to an agent program inside the sandbox, so the factory never sees the account. */
export async function login(program?: string): Promise<void> {
  if (program !== 'claude' && program !== 'opencode') throw new Error('Name claude or opencode.');
  const container = ['run', '--rm', '-it', ...LIMITS, '--volume', signIn(program), IMAGE];
  const child = spawn('docker', [...container, program, 'auth', 'login'], { stdio: 'inherit' });
  const [code] = await once(child, 'exit');
  if (code !== 0) throw new Error('The sign-in was not completed.');
}
