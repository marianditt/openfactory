import { execFile } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { type Role, readAnswerFile } from './answer.ts';
import { command, complaint, model } from './crew.ts';
import type { Workshop } from './engine.ts';
import type { StepKind } from './flow.ts';
import { Repository } from './repository.ts';
import { inSandbox, signIn } from './sandbox.ts';
import type { Result, Run, Step } from './store.ts';

const execute = promisify(execFile);
const PROMPTS = join(import.meta.dirname, 'prompts');

interface Task {
  run: Run;
  steps: Step[];
  /** The step's own folder: its prompt, log and answer stay there as evidence. */
  folder: string;
  repository: Repository;
  name: string;
  stop: AbortSignal;
}

/** Files that decide what "good" means. Their changes are pointed out to the Product Owner. */
export const isGate = (file: string) =>
  /^(package(-lock)?\.json|tsconfig\.json|biome\.json|tools\/|sandbox\/)/.test(file);

/** Workflows run on GitHub with the repository's secrets, before anyone has looked at them. */
export const isForbidden = (file: string) => file.startsWith('.github/');

/** What an agent needs to know of the run so far. */
export function history(run: Run, steps: readonly Step[]): string {
  const told = steps
    .filter((step) => step.text && step.status !== 'interrupted')
    .map((step) => `## ${step.kind} (${step.status})\n\n${step.text}`);
  return [
    `# Request of the Product Owner\n\n${run.request}`,
    '# What happened so far',
    ...told,
  ].join('\n\n');
}

export function pullRequest(run: Run, steps: readonly Step[], gates: readonly string[]): string {
  const text = (kind: Step['kind']) => steps.findLast((step) => step.kind === kind)?.text ?? '';
  return [
    `## Request\n\n${run.request}`,
    `## What changed\n\n${text('build')}`,
    `## Review\n\n${text('review')}`,
    gates.length
      ? `## Look closely\n\nThese files define the quality checks:\n\n${gates.map((file) => `- \`${file}\``).join('\n')}`
      : '',
    `Run ${run.id}. Lead: ${model(run.lead).label}. Builder: ${model(run.builder).label}.`,
  ]
    .filter(Boolean)
    .join('\n\n');
}

export class ContainerWorkshop implements Workshop {
  readonly #data: string;
  readonly #product: string;

  constructor(data: string, product: string) {
    this.#data = data;
    this.#product = product;
  }

  stepFolder(run: number, step: number): string {
    return join(this.#data, 'runs', String(run), 'steps', String(step));
  }

  async perform(
    kind: StepKind,
    run: Run,
    steps: Step[],
    id: number,
    stop: AbortSignal,
  ): Promise<Result> {
    const folder = this.stepFolder(run.id, id);
    await mkdir(folder, { recursive: true });
    const repository = new Repository(
      join(this.#data, 'runs', String(run.id)),
      `https://github.com/${this.#product}.git`,
    );
    await repository.restore();
    const task = { run, steps, folder, repository, name: `openfactory-step-${id}`, stop };
    switch (kind) {
      case 'plan':
      case 'review':
        return this.#agent(kind, run.lead, task);
      case 'build':
        return this.#build(task);
      case 'check':
        return this.#check(task);
      case 'publish':
        return this.#publish(task);
    }
  }

  async #agent(role: Role, modelId: string, task: Task): Promise<Result> {
    const input = join(task.folder, 'in');
    const output = join(task.folder, 'out');
    await mkdir(input, { recursive: true });
    await mkdir(output, { recursive: true });
    const [rules, instructions] = await Promise.all(
      ['rules', role].map((name) => readFile(join(PROMPTS, `${name}.md`), 'utf8')),
    );
    await writeFile(join(input, 'changes.diff'), await task.repository.diff());
    await writeFile(
      join(input, 'prompt.md'),
      [instructions, rules, history(task.run, task.steps)].join('\n\n'),
    );
    const chosen = model(modelId);
    const log = join(task.folder, 'log.txt');
    const code = await inSandbox({
      name: task.name,
      command: command(chosen),
      volumes: [
        `${task.repository.files}:/work${role === 'build' ? '' : ':ro'}`,
        `${input}:/in:ro`,
        `${output}:/out`,
        signIn(chosen.program),
      ],
      network: true,
      log,
      stop: task.stop,
    });
    if (code !== 0) {
      throw new Error(`${chosen.label} stopped: ${complaint(await readFile(log, 'utf8'))}`);
    }
    return readAnswerFile(role, join(output, 'answer.json'));
  }

  async #build(task: Task): Promise<Result> {
    // A broken lockfile is the builder's to repair, so a failed installation does not end the step.
    await this.#install(task);
    const result = await this.#agent('build', task.run.builder, task);
    task.stop.throwIfAborted();
    await task.repository.save();
    if (result.status === 'passed' && !(await task.repository.changedFiles()).length) {
      throw new Error('The builder reported success but changed nothing.');
    }
    return result;
  }

  async #check(task: Task): Promise<Result> {
    const forbidden = (await task.repository.changedFiles()).filter(isForbidden);
    if (forbidden.length) {
      return { status: 'rejected', text: `These files must not change: ${forbidden.join(', ')}` };
    }
    const passed =
      (await this.#install(task)) === 0 &&
      (await inSandbox({
        name: task.name,
        command: ['npm', 'run', 'check'],
        volumes: [`${task.repository.files}:/work`],
        network: false,
        log: join(task.folder, 'log.txt'),
        stop: task.stop,
      })) === 0;
    if (passed) return { status: 'passed', text: 'All checks passed.' };
    const log = await readFile(join(task.folder, 'log.txt'), 'utf8');
    return { status: 'rejected', text: `The checks failed:\n\n${log.slice(-8000)}` };
  }

  #install({ name, folder, repository, stop }: Task): Promise<number> {
    return inSandbox({
      name: `${name}-install`,
      command: ['npm', 'ci', '--ignore-scripts', '--no-audit', '--no-fund'],
      volumes: [`${repository.files}:/work`],
      network: true,
      log: join(folder, 'log.txt'),
      stop,
    });
  }

  async #publish({ run, steps, repository }: Task): Promise<Result> {
    const title = steps.findLast((step) => step.kind === 'plan' && step.title)?.title ?? '';
    const branch = `factory/run-${run.id}-${Date.parse(run.created).toString(36)}`;
    const gates = (await repository.changedFiles()).filter(isGate);
    const body = pullRequest(run, steps, gates);
    await repository.push(branch, `${title}\n\nOpenFactory run ${run.id}`);

    const where = ['--repo', this.#product, '--head', branch];
    const query = ['pr', 'list', ...where, '--json', 'url', '--jq', '.[0].url // ""'];
    const existing = (await execute('gh', query)).stdout.trim();
    if (existing) return { status: 'passed', text: existing };
    const create = ['pr', 'create', ...where, '--base', 'main', '--title', title, '--body', body];
    return { status: 'passed', text: (await execute('gh', create)).stdout.trim() };
  }
}
