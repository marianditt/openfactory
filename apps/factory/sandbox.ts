import { spawn } from 'node:child_process';
import { createWriteStream } from 'node:fs';
import { finished } from 'node:stream/promises';
import type { Program } from './crew.ts';

export const IMAGE = 'openfactory-sandbox';
const LABEL = 'openfactory.sandbox';

export interface Job {
  name: string;
  command: string[];
  /** docker --volume values */
  volumes: string[];
  network: boolean;
  log: string;
  stop: AbortSignal;
}

/** The volume that keeps one agent program's sign-in. Only that program's containers mount it. */
export const signIn = (program: Program) => `openfactory-signin-${program}:/signin`;

export const SIGN_INS = ['openfactory-signin-claude', 'openfactory-signin-opencode'];

/**
 * Finds what Docker keeps from building the image: its steps, which carry the image's name, and its
 * base. Docker itself spares whatever another build still needs.
 */
export function buildTraces(dockerfile: string): string {
  const base = /^FROM (\S+)/m.exec(dockerfile)?.[1];
  return `description~=${IMAGE}|${base}`;
}

/** No privileges, no host access beyond the named volumes, and a share of a small machine. */
export const LIMITS = [
  '--cap-drop=ALL',
  '--security-opt=no-new-privileges',
  '--pids-limit=512',
  '--memory=1500m',
  '--user=1000:1000',
];

/** Runs one command in a disposable container and returns its exit code. */
export async function inSandbox(job: Job): Promise<number> {
  job.stop.throwIfAborted();
  const log = createWriteStream(job.log, { flags: 'a' });
  const child = spawn(
    'docker',
    [
      ...['run', '--rm', '--init', '--name', job.name, '--label', LABEL, ...LIMITS],
      ...(job.network ? [] : ['--network=none']),
      ...job.volumes.flatMap((volume) => ['--volume', volume]),
      ...['--workdir', '/work', IMAGE, ...job.command],
    ],
    { stdio: ['ignore', 'pipe', 'pipe'] },
  );
  child.stdout.pipe(log, { end: false });
  child.stderr.pipe(log, { end: false });
  const kill = () => spawn('docker', ['rm', '--force', job.name], { stdio: 'ignore' });
  job.stop.addEventListener('abort', kill, { once: true });
  try {
    return await new Promise((resolve, reject) => {
      child.once('error', reject);
      child.once('close', (code) => resolve(code ?? 1));
    });
  } finally {
    job.stop.removeEventListener('abort', kill);
    log.end();
    await finished(log);
  }
}

/** Removes containers that a stopped factory left behind. */
export function removeLeftovers(): Promise<void> {
  const script = `docker ps -aq --filter label=${LABEL} | xargs -r docker rm --force`;
  return new Promise((resolve, reject) => {
    const child = spawn('sh', ['-c', script], { stdio: 'ignore' });
    child.once('error', reject);
    child.once('close', () => resolve());
  });
}
