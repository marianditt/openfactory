import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { after, test } from 'node:test';
import { down, type Machine, uninstall, up, upgrade } from '../commands.ts';
import { run, Service } from '../service.ts';

const folder = await mkdtemp(join(tmpdir(), 'openfactory-commands-'));
after(() => rm(folder, { recursive: true }));

/** A machine with real Git and files, but without Docker and systemd. */
async function installation(name: string) {
  const home = join(folder, name);
  const origin = join(home, 'origin');
  const app = join(home, 'app');
  const launcher = join(home, 'openfactory');
  const git = (...args: string[]) =>
    run('git', '-C', origin, '-c', 'user.name=T', '-c', 'user.email=t@t.invalid', ...args);
  const release = async (version: string) => {
    await writeFile(join(origin, 'version'), version);
    await git('add', '.');
    await git('commit', '--quiet', '-m', `Version ${version}`);
    await git('tag', `v${version}`);
  };
  await mkdir(origin, { recursive: true });
  await mkdir(join(origin, 'sandbox'));
  await writeFile(join(origin, 'sandbox', 'Dockerfile'), '# Image\nFROM base:1@sha256:abc\n');
  await git('init', '--quiet', '--initial-branch=main');
  await release('1');
  await run('git', 'clone', '--quiet', origin, app);
  await writeFile(launcher, '');

  const said: string[] = [];
  const events: string[] = [];
  const version = () => readFile(join(app, 'version'), 'utf8');
  const broken = new Set<string>();
  const machine: Machine = {
    app,
    installed: app,
    launcher,
    data: join(home, 'data'),
    address: 'http://factory',
    phone: () => 'http://phone',
    run: async (program, ...args) => {
      if (program === 'git') return run(program, ...args);
      events.push([program, ...args].join(' '));
      return '';
    },
    service: {
      start: async () => void events.push('start'),
      stop: async () => void events.push('stop'),
      forget: async () => void events.push('forget'),
    },
    answers: async () => false,
    isHealthy: async () => !broken.has(await version()),
    removeContainers: async () => void events.push('remove containers'),
    say: (text) => void said.push(text),
  };
  return { machine, release, version, broken, events, said, git };
}

test('AC-40 up starts the factory and says where it is', async () => {
  const { machine, events, said, broken } = await installation('up');
  await up(machine);
  const build = `docker build --tag openfactory-sandbox ${join(machine.app, 'sandbox')}`;
  assert.deepEqual(events, [build, 'stop', 'start']);
  assert.match(said.at(-1) ?? '', /http:\/\/phone/);
  await up({ ...machine, phone: () => undefined });
  assert.match(said.at(-1) ?? '', /http:\/\/factory.*Tailscale/s);
  broken.add('1');
  await assert.rejects(up(machine), /did not start/);
  const taken = { ...machine, answers: async () => true };
  await assert.rejects(up(taken), /Another program/);
});

test('AC-41 down stops the factory and its agents', async () => {
  const { machine, events } = await installation('down');
  await down(machine);
  assert.deepEqual(events, ['stop', 'remove containers']);
});

test('AC-42 upgrade switches to the newest release and says what is new', async () => {
  const { machine, release, version, events, said, git } = await installation('upgrade');
  await upgrade(machine);
  assert.match(said.at(-1) ?? '', /up to date/);
  assert.deepEqual(events, []);
  await release('9');
  await release('10');
  await git('commit', '--quiet', '--allow-empty', '-m', 'Not released yet');
  // A tag of the previous factory with the same name must not matter.
  await run('git', '-C', machine.app, 'tag', 'v10', 'HEAD');
  await upgrade(machine);
  assert.equal(await version(), '10');
  assert.equal(said.at(-1), 'This is version 10. What is new:\n- Version 10\n- Version 9');
});

test('upgrade never goes back to an older release', async () => {
  const { machine, events, said, git } = await installation('ahead');
  await git('commit', '--quiet', '--allow-empty', '-m', 'Not released yet');
  await run('git', '-C', machine.app, 'pull', '--quiet');
  await upgrade(machine);
  assert.match(said.at(-1) ?? '', /up to date/);
  assert.deepEqual(events, []);
});

test('upgrade says when there is no release', async () => {
  const { machine, git } = await installation('unreleased');
  await git('tag', '--delete', 'v1');
  await assert.rejects(upgrade(machine), /no release/);
});

test('AC-43 an upgrade that does not work is undone', async () => {
  const { machine, release, version, broken, events } = await installation('broken');
  await release('2');
  broken.add('2');
  await assert.rejects(upgrade(machine), /was undone/);
  assert.equal(await version(), '1');
  assert.equal(events.at(-1), 'start');
});

test('AC-44 uninstall leaves nothing behind', async () => {
  const { machine, events, said } = await installation('uninstall');
  await mkdir(machine.data);
  await uninstall(machine);
  for (const path of [machine.app, machine.launcher, machine.data]) assert.ok(!existsSync(path));
  assert.deepEqual(said, ['OpenFactory is removed, with all its runs and sign-ins.']);
  assert.deepEqual(events, [
    'stop',
    'remove containers',
    'forget',
    'docker image rm --force openfactory-sandbox',
    'docker volume rm --force openfactory-signin-claude openfactory-signin-opencode',
    'docker builder prune --all --force --filter description~=openfactory-sandbox|base:1@sha256:abc',
  ]);
});

test('AC-45 a copy from elsewhere is neither upgraded nor removed', async () => {
  const { machine, events } = await installation('developer');
  const elsewhere = { ...machine, installed: join(folder, 'other') };
  await assert.rejects(upgrade(elsewhere), /not put here/);
  await assert.rejects(uninstall(elsewhere), /not put here/);
  assert.ok(existsSync(machine.app));
  assert.deepEqual(events, []);
});

test('the service starts after every restart until it is stopped', async () => {
  const calls: string[] = [];
  const units = join(folder, 'units');
  const service = new Service(units, join(folder, 'linger'), async (...command) => {
    calls.push(command.join(' '));
    return '';
  });
  await service.start('/app');
  const text = await readFile(join(units, 'openfactory.service'), 'utf8');
  assert.match(text, /ExecStart=".*node.*" "\/app\/apps\/factory\/main\.ts"/);
  assert.ok(calls.includes('loginctl enable-linger'));
  assert.ok(calls.includes('systemctl --user enable openfactory.service'));
  await service.stop();
  assert.ok(!existsSync(join(units, 'openfactory.service')));
  assert.ok(calls.includes('systemctl --user stop openfactory.service'));
});

test('services without a sign-in are switched off again only if the factory allowed them', async () => {
  for (const before of ['no', 'yes']) {
    const calls: string[] = [];
    const note = join(folder, `lingered-${before}`);
    const service = new Service(join(folder, 'units'), note, async (...command) => {
      calls.push(command.join(' '));
      return command.includes('show-user') ? before : '';
    });
    await service.start('/app');
    await service.forget();
    assert.equal(calls.includes('loginctl enable-linger'), before === 'no');
    assert.equal(calls.includes('loginctl disable-linger'), before === 'no');
  }
});
