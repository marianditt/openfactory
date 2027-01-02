/** The models a run can use, and how each agent program is started without a terminal. */

export type Program = 'claude' | 'opencode';

export interface Model {
  id: string;
  label: string;
  program: Program;
}

export const MODELS: readonly Model[] = [
  { id: 'claude/opus', label: 'Claude Opus', program: 'claude' },
  { id: 'claude/sonnet', label: 'Claude Sonnet', program: 'claude' },
  { id: 'claude/haiku', label: 'Claude Haiku', program: 'claude' },
  { id: 'opencode/deepseek-v4.1-flash-free', label: 'DeepSeek Flash (free)', program: 'opencode' },
  { id: 'opencode/mimo-v2.6-flash-free', label: 'MiMo Flash (free)', program: 'opencode' },
  { id: 'opencode/hy4-flash-free', label: 'Hy4 Flash (free)', program: 'opencode' },
];

export function model(id: string): Model {
  const found = MODELS.find((candidate) => candidate.id === id);
  if (!found) throw new Error(`Unknown model: ${id}`);
  return found;
}

/** The prompt is read from /in/prompt.md, so its size and content never touch the command line. */
export function command({ id, program }: Model): string[] {
  const script =
    program === 'claude'
      ? `claude -p --model ${id.slice('claude/'.length)} --output-format stream-json --verbose \
--dangerously-skip-permissions --no-session-persistence --strict-mcp-config --setting-sources user \
< /in/prompt.md`
      : `opencode run --standalone --auto --format json -m ${id} "$(cat /in/prompt.md)" < /dev/null`;
  return ['sh', '-c', script];
}

const MAX_COMPLAINT = 500;

/** Finds why an agent program gave up, in its own words: both report errors as lines of JSON. */
export function complaint(log: string): string {
  for (const line of log.split('\n').reverse()) {
    if (!line.startsWith('{')) continue;
    try {
      const event = JSON.parse(line);
      const message =
        event.type === 'error' ? event.error?.message : event.is_error && event.result;
      if (typeof message === 'string' && message) return message.slice(0, MAX_COMPLAINT);
    } catch {
      // A program that was cut off leaves half a line.
    }
  }
  return 'It gave no reason. The log has the details.';
}
