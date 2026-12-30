/** Text exactly as it was recorded, in a box that scrolls when it is long. */
export function PlainText({ text }: { text: string }) {
  return (
    <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-words rounded-md border border-midnight-700/60 bg-midnight-950/70 p-2 font-mono text-xs text-ink-muted">
      {text}
    </pre>
  );
}
