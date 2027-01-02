import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import { mkdir, readdir, rm } from 'node:fs/promises';
import { basename, join } from 'node:path';
import { promisify } from 'node:util';

const execute = promisify(execFile);
const BASE = 'refs/factory/base';

/**
 * A run's own copy of the product. Git's directory lies outside the files that agents can see,
 * so nothing an agent writes can change what Git does on the host.
 */
export class Repository {
  readonly files: string;
  readonly #git: string;
  readonly #origin: string;

  constructor(folder: string, origin: string) {
    this.files = join(folder, 'work');
    this.#git = join(folder, 'git');
    this.#origin = origin;
  }

  /** Brings the files to the last saved state; fetches the product on first use. */
  async restore(): Promise<void> {
    if (!(await this.#hasBase())) await this.#fetch();
    await this.#run('reset', '--quiet', '--hard', 'HEAD');
    await this.#run('clean', '--quiet', '-ffdx');
  }

  async save(): Promise<void> {
    // Git would read the settings of a nested repository, and settings can start programs.
    const entries = await readdir(this.files, { recursive: true });
    if (entries.some((entry) => basename(entry).toLowerCase() === '.git')) {
      throw new Error('The work contains a nested Git repository.');
    }
    await this.#run('add', '--all');
    await this.#run('commit', '--quiet', '--allow-empty', '--message', 'Checkpoint');
  }

  diff(): Promise<string> {
    return this.#run('diff', BASE, 'HEAD');
  }

  async changedFiles(): Promise<string[]> {
    const names = await this.#run('diff', '--name-only', '--no-renames', '-z', BASE, 'HEAD');
    return names.split('\0').filter(Boolean);
  }

  /** Publishes all checkpoints as one commit. Repeating it gives the same result. */
  async push(branch: string, message: string): Promise<void> {
    const commit = await this.#run('commit-tree', 'HEAD^{tree}', '-p', BASE, '-m', message);
    await this.#run(
      'push',
      '--quiet',
      '--force',
      'origin',
      `${commit.trim()}:refs/heads/${branch}`,
    );
  }

  async #hasBase(): Promise<boolean> {
    if (!existsSync(this.#git)) return false;
    return this.#run('rev-parse', '--verify', BASE).then(
      () => true,
      () => false,
    );
  }

  async #fetch(): Promise<void> {
    await rm(this.#git, { recursive: true, force: true });
    await rm(this.files, { recursive: true, force: true });
    await mkdir(this.files, { recursive: true });
    await this.#run('init', '--quiet', '--initial-branch=work');
    await this.#run('remote', 'add', 'origin', this.#origin);
    await this.#run('fetch', '--quiet', 'origin', 'main');
    await this.#run('reset', '--quiet', '--hard', 'FETCH_HEAD');
    await this.#run('update-ref', BASE, 'HEAD');
  }

  async #run(...args: string[]): Promise<string> {
    const identity = [
      '-c',
      'user.name=OpenFactory',
      '-c',
      'user.email=factory@openfactory.invalid',
    ];
    const place = ['--git-dir', this.#git, '--work-tree', this.files];
    const { stdout } = await execute('git', [...identity, ...place, ...args], {
      cwd: this.files,
      maxBuffer: 64 * 1024 * 1024,
    });
    return stdout;
  }
}
