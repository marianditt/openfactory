import type { ReactNode } from "react";

// A small Markdown and JSON renderer for log text. It builds React elements
// only (never raw HTML), and links are limited to http(s).

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\s][^*\n]*\*|\[[^\]\n]+\]\(https?:\/\/[^\s)]+\)|https?:\/\/[^\s<>()]+[^\s<>().,;:!?])/g;

function inline(text: string): ReactNode[] {
  return text.split(INLINE).map((part, index) => {
    if (index % 2 === 0) return part;
    if (part.startsWith("`"))
      return (
        <code key={index} className="rounded bg-midnight-800/70 px-1 font-mono">
          {part.slice(1, -1)}
        </code>
      );
    if (part.startsWith("**")) return <strong key={index}>{part.slice(2, -2)}</strong>;
    if (part.startsWith("*")) return <em key={index}>{part.slice(1, -1)}</em>;
    const link = /^\[([^\]]+)\]\((.+)\)$/.exec(part);
    return (
      <a key={index} href={link ? link[2] : part} target="_blank" rel="noreferrer" className="underline">
        {link ? link[1] : part}
      </a>
    );
  });
}

const FENCE = /^\s*```/;
const HEADING = /^\s*(#{1,6})\s+(.*)$/;
const ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const QUOTE = /^\s*>\s?/;
const TABLE_RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function cells(line: string): string[] {
  return line.trim().replace(/^\||\|$/g, "").split("|").map((cell) => cell.trim());
}

function startsBlock(line: string): boolean {
  return FENCE.test(line) || HEADING.test(line) || ITEM.test(line) || QUOTE.test(line);
}

function CodeBlock({ children }: { children: string }) {
  return (
    <pre className="overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-midnight-700/60 bg-midnight-950/70 p-2 font-mono">
      {children}
    </pre>
  );
}

function markdown(source: string): ReactNode[] {
  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    const key = blocks.length;
    if (!line.trim()) {
      index += 1;
    } else if (FENCE.test(line)) {
      const body: string[] = [];
      for (index += 1; index < lines.length && !FENCE.test(lines[index]); index += 1) body.push(lines[index]);
      index += 1;
      blocks.push(<CodeBlock key={key}>{pretty(body.join("\n"))}</CodeBlock>);
    } else if (HEADING.test(line)) {
      blocks.push(
        <p key={key} role="heading" aria-level={HEADING.exec(line)![1].length} className="font-semibold">
          {inline(HEADING.exec(line)![2])}
        </p>,
      );
      index += 1;
    } else if (ITEM.test(line)) {
      const ordered = /\d/.test(ITEM.exec(line)![2]);
      const items: { depth: number; text: string }[] = [];
      while (index < lines.length) {
        const match = ITEM.exec(lines[index]);
        if (match) items.push({ depth: Math.floor(match[1].length / 2), text: match[3] });
        else if (/^\s+\S/.test(lines[index])) items[items.length - 1].text += ` ${lines[index].trim()}`;
        else break;
        index += 1;
      }
      const List = ordered ? "ol" : "ul";
      blocks.push(
        <List key={key} className={ordered ? "list-decimal pl-5" : "list-disc pl-5"}>
          {items.map((item, position) => (
            <li key={position} style={{ marginLeft: `${item.depth}rem` }}>
              {inline(item.text)}
            </li>
          ))}
        </List>,
      );
    } else if (QUOTE.test(line)) {
      const body: string[] = [];
      for (; index < lines.length && QUOTE.test(lines[index]); index += 1) body.push(lines[index].replace(QUOTE, ""));
      blocks.push(
        <blockquote key={key} className="border-l-2 border-midnight-600 pl-2">
          {markdown(body.join("\n"))}
        </blockquote>,
      );
    } else if (line.includes("|") && TABLE_RULE.test(lines[index + 1] ?? "")) {
      const head = cells(line);
      const rows: string[][] = [];
      for (index += 2; index < lines.length && lines[index].includes("|"); index += 1) rows.push(cells(lines[index]));
      blocks.push(
        <table key={key} className="border-collapse">
          <thead>
            <tr>
              {head.map((cell, column) => (
                <th key={column} className="border border-midnight-700/60 px-2 text-left">
                  {inline(cell)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, position) => (
              <tr key={position}>
                {row.map((cell, column) => (
                  <td key={column} className="border border-midnight-700/60 px-2">
                    {inline(cell)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>,
      );
    } else {
      const body = [line];
      for (index += 1; index < lines.length && lines[index].trim() && !startsBlock(lines[index]); index += 1)
        body.push(lines[index]);
      blocks.push(
        <p key={key} className="whitespace-pre-wrap">
          {inline(body.join("\n"))}
        </p>,
      );
    }
  }
  return blocks;
}

/** Indented JSON when the text is a JSON object or array, else the text. */
function pretty(text: string): string {
  const trimmed = text.trim();
  if (!/^[[{]/.test(trimmed)) return text;
  try {
    return JSON.stringify(JSON.parse(trimmed), null, 2);
  } catch {
    return text;
  }
}

/** Text shown as indented JSON or rendered Markdown, whichever it is. */
export function FormattedContent({ content }: { content: string }) {
  const formatted = pretty(content);
  if (formatted !== content) return <CodeBlock>{formatted}</CodeBlock>;
  return <div className="space-y-1">{markdown(content)}</div>;
}
