/** Decides what a run does next. Pure: the recorded steps are the only input. */

export type StepKind = 'plan' | 'build' | 'check' | 'review' | 'publish';

export type StepStatus =
  | 'working'
  | 'passed'
  | 'rejected' // the work is not good enough
  | 'question' // only the Product Owner can decide
  | 'failed' // the step itself broke: crash, timeout, unusable answer
  | 'interrupted'; // the factory stopped during the step

export interface Outcome {
  kind: StepKind | 'note';
  status: StepStatus;
}

export type Next =
  { do: StepKind } | { stop: 'waiting' | 'done' } | { stop: 'failed'; reason: string };

export const MAX_REJECTIONS = 3;
export const MAX_FAILURES = 3;
export const MAX_INTERRUPTIONS = 5;

const AFTER_PASS: Record<StepKind, Next> = {
  plan: { do: 'build' },
  build: { do: 'check' },
  check: { do: 'review' },
  review: { do: 'publish' },
  publish: { stop: 'done' },
};

/**
 * A note from the Product Owner restores every limit, so the limits hold between two notes. After a
 * broken step the work goes on there, because nothing is wrong with the work itself. Otherwise the
 * note may change the direction, so it leads to a new plan.
 */
export function next(steps: readonly Outcome[]): Next {
  const note = steps.findLastIndex((step) => step.kind === 'note');
  const sinceNote = steps.slice(note + 1);
  const count = (test: (step: Outcome) => boolean) => sinceNote.filter(test).length;

  if (count((step) => step.status === 'interrupted') >= MAX_INTERRUPTIONS) {
    return { stop: 'failed', reason: `The factory was interrupted ${MAX_INTERRUPTIONS} times.` };
  }
  const last = sinceNote.findLast((step) => step.status !== 'interrupted');
  if (!last || last.kind === 'note') {
    const before = steps.slice(0, Math.max(note, 0)).findLast((step) => step.kind !== 'note');
    return { do: before?.status === 'failed' ? (before.kind as StepKind) : 'plan' };
  }

  switch (last.status) {
    case 'passed':
      return AFTER_PASS[last.kind];
    case 'question':
      return { stop: 'waiting' };
    case 'rejected':
      return count((step) => step.status === 'rejected') < MAX_REJECTIONS
        ? { do: 'build' }
        : {
            stop: 'failed',
            reason: `The work was still rejected after ${MAX_REJECTIONS} attempts.`,
          };
    default:
      return count((step) => step.status === 'failed') < MAX_FAILURES
        ? { do: last.kind }
        : { stop: 'failed', reason: `The "${last.kind}" step could not be completed.` };
  }
}
