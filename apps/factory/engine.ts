import { setTimeout as setTimeoutAsync } from 'node:timers/promises';
import { next, type StepKind } from './flow.ts';
import type { Result, Run, Step, Store } from './store.ts';

export interface Limits {
  /** The longest a step may take, in milliseconds. */
  deadline: number;
  /** How long a stopped step may take to clean up. */
  grace: number;
}

/** Does the work of one step. It may hang, throw or lie: the engine copes with all of it. */
export interface Workshop {
  perform(kind: StepKind, run: Run, steps: Step[], id: number, stop: AbortSignal): Promise<Result>;
}

export class Engine {
  readonly #store: Store;
  readonly #workshop: Workshop;
  readonly #limits: Limits;
  #active: { run: number; cancel: AbortController } | undefined;
  #loop: Promise<void> | undefined;

  constructor(store: Store, workshop: Workshop, limits: Limits) {
    this.#store = store;
    this.#workshop = workshop;
    this.#limits = limits;
  }

  /** Continues the work of a factory that was stopped. Only one factory may do this at a time. */
  start(): Promise<void> {
    this.#store.recover();
    return this.wake();
  }

  /** Works on queued runs, one at a time, until none is left. */
  wake(): Promise<void> {
    this.#loop ??= this.#work().finally(() => {
      this.#loop = undefined;
    });
    return this.#loop;
  }

  cancel(id: number): void {
    this.#store.setStatus(id, 'cancelled');
    if (this.#active?.run === id) this.#active.cancel.abort();
  }

  async #work(): Promise<void> {
    for (let run = this.#store.nextQueued(); run; run = this.#store.nextQueued()) {
      const cancel = new AbortController();
      this.#active = { run: run.id, cancel };
      this.#store.setStatus(run.id, 'working');
      await this.#drive(run, cancel.signal);
      this.#active = undefined;
    }
  }

  async #drive(run: Run, cancelled: AbortSignal): Promise<void> {
    while (!cancelled.aborted) {
      const steps = this.#store.steps(run.id);
      const decision = next(steps);
      if ('stop' in decision) {
        this.#store.setStatus(run.id, decision.stop, 'reason' in decision ? decision.reason : '');
        return;
      }
      const id = this.#store.beginStep(run.id, decision.do);
      this.#store.endStep(id, await this.#perform(decision.do, run, steps, id, cancelled));
    }
  }

  async #perform(
    kind: StepKind,
    run: Run,
    steps: Step[],
    id: number,
    cancelled: AbortSignal,
  ): Promise<Result> {
    const late = new AbortController();
    const timer = setTimeout(() => late.abort(), this.#limits.deadline);
    const stop = AbortSignal.any([cancelled, late.signal]);
    const stopped = new Promise<Result>((resolve) => {
      stop.addEventListener('abort', () =>
        resolve(
          cancelled.aborted
            ? { status: 'interrupted', text: 'You cancelled the run.' }
            : { status: 'failed', text: 'The step took too long and was stopped.' },
        ),
      );
    });
    try {
      const work = this.#workshop.perform(kind, run, steps, id, stop);
      const result = await Promise.race([work, stopped]);
      if (stop.aborted) {
        const settled = work.then(
          () => undefined,
          () => undefined,
        );
        await Promise.race([
          settled,
          setTimeoutAsync(this.#limits.grace, undefined, { ref: false }),
        ]);
        return stopped;
      }
      return result;
    } catch (error) {
      return { status: 'failed', text: error instanceof Error ? error.message : String(error) };
    } finally {
      clearTimeout(timer);
    }
  }
}
