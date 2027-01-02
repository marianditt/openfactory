import { readFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { buildTraces, IMAGE, SIGN_INS } from './sandbox.ts';
import type { Run } from './service.ts';

/** Everything the commands touch outside their own logic. */
export interface Machine {
  /** Where the running code is. */
  app: string;
  /** Where the installer puts the code. Only this copy may be upgraded or removed. */
  installed: string;
  /** The `openfactory` command itself. */
  launcher: string;
  data: string;
  address: string;
  /** The address for the phone, if this machine is in a Tailscale network. */
  phone(): string | undefined;
  run: Run;
  service: { start(app: string): Promise<void>; stop(): Promise<void>; forget(): Promise<void> };
  /** Whether anything answers at the factory's address. */
  answers(): Promise<boolean>;
  /** Waits for the factory to answer, but not forever. */
  isHealthy(): Promise<boolean>;
  removeContainers(): Promise<void>;
  say(text: string): void;
}

export async function up(machine: Machine): Promise<void> {
  machine.say('Preparing the agents’ machine. The first time takes a few minutes.');
  await machine.run('docker', 'build', '--tag', IMAGE, join(machine.app, 'sandbox'));
  await machine.service.stop();
  if (await machine.answers()) throw new Error(`Another program uses ${machine.address}`);
  await machine.service.start(machine.app);
  if (!(await machine.isHealthy())) {
    throw new Error('OpenFactory did not start. See: journalctl --user --unit openfactory');
  }
  const phone = machine.phone();
  machine.say(
    phone
      ? `OpenFactory is running. Open it on your phone or computer: ${phone}`
      : `OpenFactory is running, but only on this machine: ${machine.address}
Connect this machine and your phone to Tailscale to use it there. Nothing else is needed.`,
  );
}

export async function down(machine: Machine): Promise<void> {
  await stop(machine);
  machine.say('OpenFactory is stopped. Unfinished runs continue after "openfactory up".');
}

export async function upgrade(machine: Machine): Promise<void> {
  requireInstalled(machine);
  const git = (...args: string[]) => machine.run('git', '-C', machine.app, ...args);
  // Asks GitHub, because tags on this machine may be outdated.
  const order = '--sort=-version:refname';
  const releases = await git('ls-remote', '--tags', '--refs', order, 'origin', 'v*');
  const version = /refs\/tags\/v(\S+)/.exec(releases)?.[1];
  if (!version) throw new Error('There is no release yet.');
  await git('fetch', '--quiet', '--no-tags', 'origin', `refs/tags/v${version}`);
  const newest = await git('rev-parse', 'FETCH_HEAD^{commit}');
  const current = await git('rev-parse', 'HEAD');
  // Nothing is left to add if this copy already contains the release.
  if ((await git('merge-base', newest, current)) === newest) {
    machine.say(`OpenFactory is up to date. The newest version is ${version}.`);
    return;
  }
  const changes = await git('log', '--format=- %s', `${current}..${newest}`);
  try {
    await git('checkout', '--quiet', '--force', '--detach', newest);
    await up(machine);
  } catch (error) {
    machine.say('The new version does not work. Returning to the previous one.');
    await git('checkout', '--quiet', '--force', '--detach', current);
    await up(machine);
    throw new Error('The upgrade was undone. The previous version is running.', { cause: error });
  }
  machine.say(`This is version ${version}. What is new:\n${changes}`);
}

export async function uninstall(machine: Machine): Promise<void> {
  requireInstalled(machine);
  const traces = buildTraces(await readFile(join(machine.app, 'sandbox', 'Dockerfile'), 'utf8'));
  await stop(machine);
  await machine.service.forget();
  await machine.run('docker', 'image', 'rm', '--force', IMAGE);
  await machine.run('docker', 'volume', 'rm', '--force', ...SIGN_INS);
  await machine.run('docker', 'builder', 'prune', '--all', '--force', '--filter', traces);
  await rm(machine.data, { recursive: true, force: true });
  await rm(machine.app, { recursive: true });
  await rm(machine.launcher, { force: true });
  machine.say('OpenFactory is removed, with all its runs and sign-ins.');
}

async function stop(machine: Machine): Promise<void> {
  await machine.service.stop();
  await machine.removeContainers();
}

/** Protects a developer's own copy, which may hold unsaved work. */
function requireInstalled({ app, installed }: Machine): void {
  if (app !== installed) throw new Error(`This copy was not put here by the installer: ${app}`);
}
