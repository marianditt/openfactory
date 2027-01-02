/** Verifies that documents, requirements, issues and tests fit together. */
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import { dirname, join, normalize, relative } from 'node:path';

const IGNORED = new Set(['node_modules', '.git']);
const MAX_ISSUE_LINES = 30;
const ISSUE = /^product\/epics\/[^/]+\/(?!README)[^/]+\.md$/;
const CODE_REFERENCE = /`|\bapps\/|\.(ts|js)\b/;

export type Files = Map<string, string>;

export function readFiles(root: string, folder = root): Files {
  const files: Files = new Map();
  for (const entry of readdirSync(folder, { withFileTypes: true })) {
    const path = join(folder, entry.name);
    if (IGNORED.has(entry.name) || entry.name.startsWith('.')) continue;
    if (entry.isDirectory())
      for (const [name, text] of readFiles(root, path)) files.set(name, text);
    else if (/\.(md|test\.ts)$/.test(entry.name)) {
      files.set(relative(root, path), readFileSync(path, 'utf8'));
    }
  }
  return files;
}

const headings = (text: string) => [...text.matchAll(/^#{1,6} (.+)$/gm)].map((m) => m[1] as string);

/** The anchor that GitHub gives a heading. */
const anchor = (heading: string) =>
  heading
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s_-]/gu, '')
    .replace(/\s/g, '-');

const withoutCode = (text: string) => text.replace(/```[\s\S]*?```|`[^`\n]*`/g, '');

interface Link {
  path: string;
  anchor: string;
}

function links(file: string, text: string): Link[] {
  return [...withoutCode(text).matchAll(/\]\(([^)\s]+)\)/g)]
    .map((match) => match[1] as string)
    .filter((target) => !/^[a-z]+:/.test(target))
    .map((target) => {
      const [path, hash = ''] = target.split('#');
      return { path: path ? normalize(join(dirname(file), path)) : file, anchor: hash };
    });
}

function checkLinks(files: Files, exists: (path: string) => boolean): string[] {
  const problems: string[] = [];
  const reached = new Set<string>();
  const visit = (file: string) => {
    if (reached.has(file)) return;
    reached.add(file);
    for (const link of links(file, files.get(file) ?? '')) {
      const target = files.get(link.path);
      if (!exists(link.path)) problems.push(`${file}: broken link to ${link.path}`);
      else if (
        link.anchor &&
        !headings(target ?? '')
          .map(anchor)
          .includes(link.anchor)
      ) {
        problems.push(`${file}: ${link.path} has no heading #${link.anchor}`);
      }
      if (target !== undefined) visit(link.path);
    }
  };
  visit('README.md');
  for (const file of files.keys()) {
    // Prompts are templates of the factory, not documents for readers.
    if (file.endsWith('.md') && !file.includes('/prompts/') && !reached.has(file)) {
      problems.push(`${file}: no path of links leads here from README.md`);
    }
  }
  return problems;
}

function checkCriteria(files: Files): string[] {
  const problems: string[] = [];
  const tests = [...files]
    .filter(([file]) => file.endsWith('.test.ts'))
    .flatMap(([, text]) => [...text.matchAll(/^\s*test\('(AC-\d+) /gm)].map((m) => m[1] as string));
  const known = new Set<string>();

  for (const [file, text] of files) {
    if (!file.startsWith('product/requirements/')) continue;
    for (const section of text.split(/^(?=### )/m).filter((part) => part.startsWith('### '))) {
      const id = /^### (AC-\d+) \S/.exec(section)?.[1];
      if (!id) {
        problems.push(`${file}: a criterion has no number: ${section.split('\n')[0]}`);
        continue;
      }
      if (known.has(id)) problems.push(`${file}: ${id} exists twice`);
      known.add(id);
      if (!/\*\*Given\*\* [\s\S]*\*\*When\*\* [\s\S]*\*\*Then\*\* /.test(section)) {
        problems.push(`${file}: ${id} is not written as given, when, then`);
      }
      const state = /^- \*\*State:\*\* (proven|planned)$/m.exec(section)?.[1];
      const count = tests.filter((test) => test === id).length;
      if (!state) problems.push(`${file}: ${id} is neither proven nor planned`);
      if (state === 'proven' && count !== 1)
        problems.push(`${file}: ${id} has ${count} tests, not 1`);
      if (state === 'planned' && count) problems.push(`${file}: ${id} has a test but is planned`);
    }
  }
  for (const id of tests) if (!known.has(id)) problems.push(`A test names the unknown ${id}`);
  return problems;
}

function checkIssues(files: Files): string[] {
  const problems: string[] = [];
  for (const [file, text] of files) {
    if (!ISSUE.test(file)) continue;
    const state = /^- \*\*State:\*\* (outlined|refined|done)$/m.exec(text)?.[1];
    if (!state) problems.push(`${file}: the state must be outlined, refined or done`);
    if (!/^- \*\*Depends on:\*\* \S/m.test(text))
      problems.push(`${file}: dependencies are missing`);
    if (!/^\*\*Goal:\*\* \S/m.test(text)) problems.push(`${file}: the goal is missing`);
    if (state !== 'outlined' && !/#ac-\d+/.test(text))
      problems.push(`${file}: criteria are missing`);
    if (text.split('\n').length > MAX_ISSUE_LINES) problems.push(`${file}: the issue is too long`);
    if (CODE_REFERENCE.test(text)) problems.push(`${file}: issues must not mention code`);
  }
  return problems;
}

export function check(files: Files, exists: (path: string) => boolean): string[] {
  return [...checkLinks(files, exists), ...checkCriteria(files), ...checkIssues(files)];
}

if (import.meta.main) {
  const root = join(import.meta.dirname, '..');
  const files = readFiles(root);
  const exists = (path: string) =>
    !path.startsWith('..') && existsSync(join(root, path)) && statSync(join(root, path)).isFile();
  const problems = check(files, exists);
  for (const problem of problems) console.error(problem);
  console.log(`${files.size} files checked, ${problems.length} problems`);
  process.exitCode = problems.length ? 1 : 0;
}
