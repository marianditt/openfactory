import { describe, expect, it } from "vitest";
import { diffTotals, parseDiff } from "./diff";

const TWO_FILES = [
  "diff --git a/src/one.ts b/src/one.ts",
  "index 1111111..2222222 100644",
  "--- a/src/one.ts",
  "+++ b/src/one.ts",
  "@@ -1,3 +1,4 @@",
  " context line",
  "-old line",
  "+new line",
  "+another new line",
  "diff --git a/src/two.ts b/src/two.ts",
  "new file mode 100644",
  "--- /dev/null",
  "+++ b/src/two.ts",
  "@@ -0,0 +1,1 @@",
  "+created line",
  "\\ No newline at end of file",
].join("\n");

describe("parseDiff", () => {
  it("splits a raw diff into files with counted and numbered rows", () => {
    const files = parseDiff(TWO_FILES);

    // given the two file headers, each file keeps its own path
    expect(files.map((file) => file.path)).toEqual(["src/one.ts", "src/two.ts"]);

    const one = files[0]!;
    // index/---/+++ lines are structural, not content
    expect(one.rows.map((row) => row.type)).toEqual([
      "meta",
      "meta",
      "meta",
      "hunk",
      "context",
      "del",
      "add",
      "add",
    ]);
    expect(one.additions).toBe(2);
    expect(one.deletions).toBe(1);

    // content rows carry their text without the +/- prefix
    expect(one.rows.find((row) => row.type === "add")!.text).toBe("new line");

    // line numbers walk the hunk's old and new sides independently
    const context = one.rows.find((row) => row.type === "context")!;
    expect(context.oldNo).toBe(1);
    expect(context.newNo).toBe(1);
    expect(one.rows.filter((row) => row.type === "add").map((row) => row.newNo)).toEqual([
      2, 3,
    ]);
    expect(one.rows.find((row) => row.type === "del")!.oldNo).toBe(2);

    // a new file's first addition is its new line 1
    expect(files[1]!.rows.find((row) => row.type === "add")!.newNo).toBe(1);
  });

  it("ignores anything before the first file header", () => {
    // given leading noise without a diff header
    const files = parseDiff("noise\n@@ -1 +1 @@\n+orphan line\n");
    // then nothing is parsed into a file
    expect(files).toEqual([]);
  });

  it("keeps numbering across several hunks in one file", () => {
    const raw = [
      "diff --git a/src/big.ts b/src/big.ts",
      "@@ -10,2 +10,2 @@",
      " keep",
      "-drop",
      "+kept",
      "@@ -40,1 +40,2 @@",
      " anchor",
      "+extra",
    ].join("\n");

    const rows = parseDiff(raw)[0]!.rows;

    // both hunk headers were kept
    expect(rows.filter((row) => row.type === "hunk")).toHaveLength(2);

    // and each hunk restarts its numbering where its header says
    expect(rows.find((row) => row.text === "kept")!.newNo).toBe(11);
    expect(rows.find((row) => row.text === "extra")!.newNo).toBe(41);
  });
});

describe("diffTotals", () => {
  it("sums additions and deletions across files", () => {
    expect(diffTotals(parseDiff(TWO_FILES))).toEqual({ additions: 3, deletions: 1 });
    expect(diffTotals([])).toEqual({ additions: 0, deletions: 0 });
  });
});
