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

/** A rendered block and the index of the first line after it. */
interface Block {
  node: ReactNode;
  next: number;
}

/** The first index from `start` whose line does not belong to the block. */
function endOf(lines: string[], start: number, belongs: (line: string) => boolean): number {
  let index = start;
  while (index < lines.length && belongs(lines[index])) index += 1;
  return index;
}

function fenced(lines: string[], start: number, key: number): Block {
  const end = endOf(lines, start + 1, (line) => !FENCE.test(line));
  const body = lines.slice(start + 1, end).join("\n");
  return { node: <CodeBlock key={key}>{pretty(body)}</CodeBlock>, next: end + 1 };
}

function heading(lines: string[], start: number, key: number): Block {
  const [, marks, text] = HEADING.exec(lines[start])!;
  const node = (
    <p key={key} role="heading" aria-level={marks.length} className="font-semibold">
      {inline(text)}
    </p>
  );
  return { node, next: start + 1 };
}

interface ListEntry {
  depth: number;
  text: string;
}

/** Adds a line to the list; false when the line is not part of it. */
function addListLine(items: ListEntry[], line: string): boolean {
  const match = ITEM.exec(line);
  if (match) {
    items.push({ depth: Math.floor(match[1].length / 2), text: match[3] });
    return true;
  }
  if (!/^\s+\S/.test(line)) return false;
  items[items.length - 1].text += ` ${line.trim()}`;
  return true;
}

function list(lines: string[], start: number, key: number): Block {
  const ordered = /\d/.test(ITEM.exec(lines[start])![2]);
  const items: ListEntry[] = [];
  const next = endOf(lines, start, (line) => addListLine(items, line));
  const List = ordered ? "ol" : "ul";
  const node = (
    <List key={key} className={ordered ? "list-decimal pl-5" : "list-disc pl-5"}>
      {items.map((item, position) => (
        <li key={position} style={{ marginLeft: `${item.depth}rem` }}>
          {inline(item.text)}
        </li>
      ))}
    </List>
  );
  return { node, next };
}

function quote(lines: string[], start: number, key: number): Block {
  const next = endOf(lines, start, (line) => QUOTE.test(line));
  const body = lines.slice(start, next).map((line) => line.replace(QUOTE, ""));
  const node = (
    <blockquote key={key} className="border-l-2 border-midnight-600 pl-2">
      {markdown(body.join("\n"))}
    </blockquote>
  );
  return { node, next };
}

function table(lines: string[], start: number, key: number): Block {
  const head = cells(lines[start]);
  const next = endOf(lines, start + 2, (line) => line.includes("|"));
  const rows = lines.slice(start + 2, next).map(cells);
  const node = (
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
    </table>
  );
  return { node, next };
}

function paragraph(lines: string[], start: number, key: number): Block {
  const next = endOf(lines, start + 1, (line) => Boolean(line.trim()) && !startsBlock(line));
  const node = (
    <p key={key} className="whitespace-pre-wrap">
      {inline(lines.slice(start, next).join("\n"))}
    </p>
  );
  return { node, next };
}

/** The renderer for the block that begins on a non-blank line. */
function blockReader(line: string, following: string) {
  if (FENCE.test(line)) return fenced;
  if (HEADING.test(line)) return heading;
  if (ITEM.test(line)) return list;
  if (QUOTE.test(line)) return quote;
  if (line.includes("|") && TABLE_RULE.test(following)) return table;
  return paragraph;
}

function markdown(source: string): ReactNode[] {
  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let index = 0;
  while (index < lines.length) {
    if (!lines[index].trim()) {
      index += 1;
      continue;
    }
    const read = blockReader(lines[index], lines[index + 1] ?? "");
    const { node, next } = read(lines, index, blocks.length);
    blocks.push(node);
    index = next;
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
