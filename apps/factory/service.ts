import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdir, rm, writeFile } from 'node:fs/promises';
import { userInfo } from 'node:os';
import { dirname, join } from 'node:path';
import { promisify } from 'node:util';

const execute = promisify(execFile);
const UNIT = 'openfactory.service';

/** Runs a program and returns its output. Throws when the program fails. */
export type Run = (program: string, ...args: string[]) => Promise<string>;

export const run: Run = async (program, ...args) =>
  (await execute(program, args, { maxBuffer: 64 * 1024 * 1024 })).stdout.trim();

/** What systemd needs to know. The path is fixed, because services do not read shell profiles. */
export const unit = (app: string, node: string, path: string) => `[Unit]
Description=OpenFactory

[Service]
ExecStart="${node}" "${join(app, 'apps/factory/main.ts')}"
Environment="PATH=${path}"
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
`;

/** The factory as a service of the signed-in user, which also runs while nobody is signed in. */
export class Service {
  readonly #folder: string;
  readonly #lingerNote: string;
  readonly #run: Run;

  /** The note remembers that the factory, not the user, let services run without a sign-in. */
  constructor(folder: string, lingerNote: string, execute: Run = run) {
    this.#folder = folder;
    this.#lingerNote = lingerNote;
    this.#run = execute;
  }

  async start(app: string): Promise<void> {
    await mkdir(this.#folder, { recursive: true });
    await writeFile(
      join(this.#folder, UNIT),
      unit(app, process.execPath, process.env.PATH ?? '/usr/bin:/bin'),
    );
    await this.#enableLinger();
    await this.#run('systemctl', '--user', 'daemon-reload');
    await this.#run('systemctl', '--user', 'enable', UNIT);
    await this.#run('systemctl', '--user', 'restart', UNIT);
  }

  async #enableLinger(): Promise<void> {
    const user = userInfo().username;
    const lingers = await this.#run('loginctl', 'show-user', user, '--property=Linger', '--value');
    if (lingers === 'yes') return;
    await mkdir(dirname(this.#lingerNote), { recursive: true, mode: 0o700 });
    await writeFile(this.#lingerNote, '');
    await this.#run('loginctl', 'enable-linger');
  }

  /** Gives the machine back the way it was before the first start. */
  async forget(): Promise<void> {
    if (existsSync(this.#lingerNote)) await this.#run('loginctl', 'disable-linger');
  }

  /** Also works when the service does not exist. */
  async stop(): Promise<void> {
    await rm(join(this.#folder, UNIT), { force: true });
    await this.#run('systemctl', '--user', 'stop', UNIT).catch(() => undefined);
    await rm(join(this.#folder, 'default.target.wants', UNIT), { force: true });
    await this.#run('systemctl', '--user', 'daemon-reload');
  }
}
