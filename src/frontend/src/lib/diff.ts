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

export function parseDiff(raw: string): DiffFile[] {
  const files: DiffFile[] = [];
  let current: DiffFile | null = null;
  let oldNo = 0;
  let newNo = 0;

  for (const line of raw.split("\n")) {
    if (line.startsWith("diff --git ")) {
      const match = / b\/(.+)$/.exec(line);
      current = {
        path: match?.[1] ?? line.replace("diff --git ", ""),
        rows: [],
        additions: 0,
        deletions: 0,
      };
      files.push(current);
      oldNo = 0;
      newNo = 0;
      continue;
    }

    if (!current) continue;

    if (line.startsWith("@@")) {
      const match = HUNK.exec(line);
      oldNo = match ? Number(match[1]) : 0;
      newNo = match ? Number(match[2]) : 0;
      current.rows.push({ type: "hunk", text: line });
      continue;
    }

    if (
      line.startsWith("index ") ||
      line.startsWith("new file mode") ||
      line.startsWith("deleted file mode") ||
      line.startsWith("similarity index") ||
      line.startsWith("rename from") ||
      line.startsWith("rename to") ||
      line.startsWith("\\ No newline")
    ) {
      current.rows.push({ type: "meta", text: line });
      continue;
    }

    if (line.startsWith("--- ") || line.startsWith("+++ ")) {
      current.rows.push({ type: "meta", text: line });
      continue;
    }

    if (line.startsWith("+")) {
      current.rows.push({ type: "add", text: line.slice(1), newNo });
      current.additions += 1;
      newNo += 1;
      continue;
    }

    if (line.startsWith("-")) {
      current.rows.push({ type: "del", text: line.slice(1), oldNo });
      current.deletions += 1;
      oldNo += 1;
      continue;
    }

    if (line.startsWith(" ")) {
      current.rows.push({ type: "context", text: line.slice(1), oldNo, newNo });
      oldNo += 1;
      newNo += 1;
      continue;
    }

    if (line === "") {
      current.rows.push({ type: "context", text: "", oldNo, newNo });
      oldNo += 1;
      newNo += 1;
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
