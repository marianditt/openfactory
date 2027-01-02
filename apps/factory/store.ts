import { DatabaseSync } from 'node:sqlite';
import type { StepKind, StepStatus } from './flow.ts';

export type RunStatus = 'queued' | 'working' | 'waiting' | 'done' | 'failed' | 'cancelled';

export interface Run {
  id: number;
  request: string;
  lead: string;
  builder: string;
  status: RunStatus;
  reason: string;
  created: string;
}

export interface Step {
  id: number;
  run: number;
  kind: StepKind | 'note';
  status: StepStatus;
  /** What the step found or produced, in words. */
  text: string;
  title: string;
  started: string;
  ended: string | null;
}

export interface Result {
  status: Exclude<StepStatus, 'working'>;
  text: string;
  title?: string;
}

// The triggers keep the audit trail intact: steps are never deleted, and finished steps never change.
const SCHEMA = `
  PRAGMA journal_mode = WAL;
  CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, request TEXT NOT NULL, lead TEXT NOT NULL,
    builder TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL, created TEXT NOT NULL
  ) STRICT;
  CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run INTEGER NOT NULL REFERENCES runs(id),
    kind TEXT NOT NULL, status TEXT NOT NULL, text TEXT NOT NULL, title TEXT NOT NULL,
    started TEXT NOT NULL, ended TEXT
  ) STRICT;
  CREATE TRIGGER IF NOT EXISTS runs_stay BEFORE DELETE ON runs
    BEGIN SELECT RAISE(ABORT, 'runs are never deleted'); END;
  CREATE TRIGGER IF NOT EXISTS steps_stay BEFORE DELETE ON steps
    BEGIN SELECT RAISE(ABORT, 'steps are never deleted'); END;
  CREATE TRIGGER IF NOT EXISTS steps_final BEFORE UPDATE ON steps WHEN OLD.ended IS NOT NULL
    BEGIN SELECT RAISE(ABORT, 'finished steps never change'); END;
`;

const now = () => new Date().toISOString();

export class Store {
  readonly #db: DatabaseSync;

  constructor(path: string) {
    this.#db = new DatabaseSync(path);
    this.#db.exec(SCHEMA);
  }

  addRun(request: string, lead: string, builder: string): Run {
    const { lastInsertRowid } = this.#db
      .prepare(
        `INSERT INTO runs (request, lead, builder, status, reason, created)
         VALUES (?, ?, ?, 'queued', '', ?)`,
      )
      .run(request, lead, builder, now());
    return this.run(Number(lastInsertRowid)) as Run;
  }

  run(id: number): Run | undefined {
    return this.#db.prepare('SELECT * FROM runs WHERE id = ?').get(id) as Run | undefined;
  }

  runs(): Run[] {
    return this.#db.prepare('SELECT * FROM runs ORDER BY id DESC').all() as unknown as Run[];
  }

  nextQueued(): Run | undefined {
    return this.#db
      .prepare(`SELECT * FROM runs WHERE status = 'queued' ORDER BY id LIMIT 1`)
      .get() as Run | undefined;
  }

  setStatus(id: number, status: RunStatus, reason = ''): void {
    this.#db.prepare('UPDATE runs SET status = ?, reason = ? WHERE id = ?').run(status, reason, id);
  }

  steps(run: number): Step[] {
    return this.#db
      .prepare('SELECT * FROM steps WHERE run = ? ORDER BY id')
      .all(run) as unknown as Step[];
  }

  beginStep(run: number, kind: StepKind): number {
    return Number(
      this.#db
        .prepare(
          `INSERT INTO steps (run, kind, status, text, title, started)
           VALUES (?, ?, 'working', '', '', ?)`,
        )
        .run(run, kind, now()).lastInsertRowid,
    );
  }

  endStep(id: number, { status, text, title = '' }: Result): void {
    this.#db
      .prepare('UPDATE steps SET status = ?, text = ?, title = ?, ended = ? WHERE id = ?')
      .run(status, text, title, now(), id);
  }

  addNote(run: number, text: string): void {
    this.#db
      .prepare(
        `INSERT INTO steps (run, kind, status, text, title, started, ended)
         VALUES (?, 'note', 'passed', ?, '', ?, ?)`,
      )
      .run(run, text, now(), now());
  }

  /** After a restart, the step that was cut off is recorded and its run goes on. */
  recover(): void {
    this.#db
      .prepare(
        `UPDATE steps SET status = 'interrupted', text = 'The factory stopped during this step.',
         ended = ? WHERE ended IS NULL`,
      )
      .run(now());
    this.#db.exec(`UPDATE runs SET status = 'queued' WHERE status = 'working'`);
  }
}
