import { homedir } from 'node:os';
import { join } from 'node:path';
import { setTimeout } from 'node:timers/promises';
import { down, type Machine, uninstall, up, upgrade } from './commands.ts';
import { ADDRESS, DATA, PORT } from './environment.ts';
import { login } from './login.ts';
import { phoneAddress } from './phone.ts';
import { removeLeftovers } from './sandbox.ts';
import { run, Service } from './service.ts';

const START_SECONDS = 30;

const HELP = `Usage: openfactory <command>

  up                       Start OpenFactory, now and after every restart
  down                     Stop it
  upgrade                  Switch to the newest version
  uninstall                Remove it completely, with its runs and sign-ins
  login claude|opencode    Sign in to an AI account`;

const home = homedir();
const config = process.env.XDG_CONFIG_HOME ?? join(home, '.config');

const answersAt = async (address: string) =>
  (await fetch(`${address}/api/runs`).catch(() => undefined))?.ok ?? false;
const phone = () => {
  const address = phoneAddress();
  return address && `http://${address}:${PORT}`;
};

const machine: Machine = {
  app: join(import.meta.dirname, '..', '..'),
  installed: join(home, '.local', 'lib', 'openfactory'),
  launcher: join(home, '.local', 'bin', 'openfactory'),
  data: DATA,
  address: ADDRESS,
  phone,
  run,
  service: new Service(join(config, 'systemd', 'user'), join(DATA, 'enabled-linger')),
  answers: () => answersAt(ADDRESS),
  async isHealthy() {
    for (let second = 0; second < START_SECONDS; second++) {
      await setTimeout(1000);
      if ((await answersAt(ADDRESS)) && (await answersAt(phone() ?? ADDRESS))) return true;
    }
    return false;
  },
  removeContainers: removeLeftovers,
  say: console.log,
};

const commands: Record<string, (argument?: string) => Promise<void>> = {
  up: () => up(machine),
  down: () => down(machine),
  upgrade: () => upgrade(machine),
  uninstall: () => uninstall(machine),
  login,
};

const [name = 'help', argument] = process.argv.slice(2);
const command = Object.hasOwn(commands, name) ? commands[name] : undefined;
if (command) {
  await command(argument).catch((error: Error) => {
    console.error(error.message);
    process.exitCode = 1;
  });
} else {
  console.log(HELP);
  process.exitCode = ['help', '--help', '-h'].includes(name) ? 0 : 1;
}
