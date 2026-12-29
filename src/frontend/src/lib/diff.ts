export type DiffRowType = "file" | "hunk" | "add" | "del" | "context" | "meta";

export interface DiffRow {
  type: DiffRowType;
  text: string;
  oldNo?: number;
  newNo?: number;
}

export interface DiffFile {
  path: string;
  rows: DiffRow[];
  additions: number;
  deletions: number;
}

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

const META_PREFIXES = [
  "index ",
  "new file mode",
  "deleted file mode",
  "similarity index",
  "rename from",
  "rename to",
  "\\ No newline",
  "--- ",
  "+++ ",
];

/** The next line numbers on both sides of the current hunk. */
interface Cursor {
  oldNo: number;
  newNo: number;
}

function startFile(line: string): DiffFile {
  const match = / b\/(.+)$/.exec(line);
  return {
    path: match?.[1] ?? line.replace("diff --git ", ""),
    rows: [],
    additions: 0,
    deletions: 0,
  };
}

function startHunk(file: DiffFile, cursor: Cursor, line: string): void {
  const match = HUNK.exec(line);
  cursor.oldNo = match ? Number(match[1]) : 0;
  cursor.newNo = match ? Number(match[2]) : 0;
  file.rows.push({ type: "hunk", text: line });
}

function addContent(file: DiffFile, cursor: Cursor, line: string): void {
  if (line.startsWith("+")) {
    file.rows.push({ type: "add", text: line.slice(1), newNo: cursor.newNo });
    file.additions += 1;
    cursor.newNo += 1;
  } else if (line.startsWith("-")) {
    file.rows.push({ type: "del", text: line.slice(1), oldNo: cursor.oldNo });
    file.deletions += 1;
    cursor.oldNo += 1;
  } else if (line === "" || line.startsWith(" ")) {
    file.rows.push({ type: "context", text: line.slice(1), oldNo: cursor.oldNo, newNo: cursor.newNo });
    cursor.oldNo += 1;
    cursor.newNo += 1;
  }
}

function addLine(file: DiffFile, cursor: Cursor, line: string): void {
  if (line.startsWith("@@")) {
    startHunk(file, cursor, line);
  } else if (META_PREFIXES.some((prefix) => line.startsWith(prefix))) {
    file.rows.push({ type: "meta", text: line });
  } else {
    addContent(file, cursor, line);
  }
}

export function parseDiff(raw: string): DiffFile[] {
  const files: DiffFile[] = [];
  let current: DiffFile | null = null;
  const cursor: Cursor = { oldNo: 0, newNo: 0 };

  for (const line of raw.split("\n")) {
    if (line.startsWith("diff --git ")) {
      current = startFile(line);
      files.push(current);
      cursor.oldNo = 0;
      cursor.newNo = 0;
    } else if (current) {
      addLine(current, cursor, line);
    }
  }

  return files;
}

export function diffTotals(files: DiffFile[]): { additions: number; deletions: number } {
  return files.reduce(
    (total, file) => ({
      additions: total.additions + file.additions,
      deletions: total.deletions + file.deletions,
    }),
    { additions: 0, deletions: 0 },
  );
}
