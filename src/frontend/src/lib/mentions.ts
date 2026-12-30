// Whom an @ in the human's words names.

const AGENTS = [
  "orchestrator",
  "tester",
  "implementer",
  "implementation_reviewer",
  "planner",
  "plan_reviewer",
];

/** The agents a text names, as the factory reads it. An unknown name is only text. */
export function mentionedIn(text: string): string[] {
  const names = [...text.matchAll(/(?<![\w`./@-])@([a-z]+(?:[_-][a-z]+)*)(?![\w-])/gi)].map(
    (found) => found[1].toLowerCase().replaceAll("-", "_"),
  );
  return AGENTS.filter((agent) => names.includes(agent));
}

/** The name being typed right before the cursor, without its @; null when there is none. */
export function nameBeingTyped(text: string, cursor: number): string | null {
  const found = /(?<![\w`./@-])@([a-z_-]*)$/i.exec(text.slice(0, cursor));
  return found ? found[1].toLowerCase() : null;
}
