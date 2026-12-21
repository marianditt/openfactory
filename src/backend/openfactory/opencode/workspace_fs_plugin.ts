// Factory-managed OpenCode plugin: one workspace-scoped bulk filesystem tool.
//
// Injected into the per-run bundle by bundle.py, so it only exists inside
// factory agent sandboxes. The root is the plugin's own OpenCode location (the
// checked out workspace, whatever that directory is), never a hardcoded path.

import { Plugin } from "@opencode/plugin"
import { promises as fs } from "node:fs"
import path from "node:path"
import os from "node:os"

const TOOL = "bulk_fs"
const NAMESPACE = "workspace"
const TOOL_NAME = "workspace_bulk_fs"
const RESERVED = new Set([
  ".git",
  ".opencode",
  ".openfactory",
  "openfactory.yaml",
  "opencode.json",
  "opencode.jsonc",
  "AGENTS.md",
])
const MAX_ITEMS = 2000
const MAX_SELECTOR_LENGTH = 1000
const OPERATIONS = ["move", "copy", "delete", "rename"]
const KINDS = ["glob", "regex", "literal"]
const TEMPLATE = /\{(path|suffix|basename|name|stem|ext)\}/g
const HAS_TEMPLATE = /\{(path|suffix|basename|name|stem|ext)\}/

function fail(message) {
  throw new Error(`${TOOL_NAME}: ${message}`)
}

function asRel(value, label, allowReserved = false) {
  if (typeof value !== "string" || value.length === 0) {
    fail(`${label} must be a non-empty workspace-relative path`)
  }
  if (value.length > MAX_SELECTOR_LENGTH) {
    fail(`${label} is longer than ${MAX_SELECTOR_LENGTH} characters`)
  }
  if (value.includes("\0")) fail(`${label} contains a NUL byte`)
  if (value.includes("\\")) fail(`${label} contains a backslash; use "/" separators`)
  if (path.isAbsolute(value) || value.startsWith("~")) {
    fail(`${label} must be relative to the workspace, got ${JSON.stringify(value)}`)
  }
  const cleaned = value.replace(/^\.\//, "").replace(/\/+$/, "")
  const parts = cleaned.split("/")
  if (parts.some((part) => part === "" || part === "." || part === "..")) {
    fail(`${label} must not contain empty, "." or ".." segments: ${JSON.stringify(value)}`)
  }
  const rel = parts.join("/")
  if (!allowReserved && RESERVED.has(parts[0])) fail(`${label} targets a factory-managed path: ${rel}`)
  return rel
}

function inside(root, absolute) {
  const rel = path.relative(root, absolute)
  return (
    rel === "" ||
    (rel !== ".." && !rel.startsWith(`..${path.sep}`) && !path.isAbsolute(rel))
  )
}

async function statOrNull(absolute) {
  try {
    return await fs.stat(absolute)
  } catch (error) {
    if (error && (error.code === "ENOENT" || error.code === "ENOTDIR")) return null
    throw error
  }
}

// Resolve a workspace-relative path one component at a time. Any symlink in
// the path is rejected: an internal one changes copy/move semantics, and an
// external one is a workspace escape. Missing targets are allowed only when
// the path is a destination.
async function resolvedWithin(root, rel, mustExist) {
  const parts = rel.split("/")
  let current = root
  for (let index = 0; index < parts.length; index += 1) {
    const part = parts[index]
    const candidate = path.join(current, part)
    let stat
    try {
      stat = await fs.lstat(candidate)
    } catch (error) {
      if (error && error.code === "ENOENT") {
        if (mustExist) fail(`path does not exist in the workspace: ${rel}`)
        // Nothing below a missing component can be a symlink; keep the full
        // lexical destination instead of returning the last existing parent.
        return path.join(candidate, ...parts.slice(index + 1))
      }
      if (error && error.code === "ENOTDIR") {
        fail(`a parent of ${rel} is not a directory`)
      }
      throw error
    }
    if (stat.isSymbolicLink()) {
      const target = await fs.realpath(candidate)
      if (!inside(root, target)) {
        fail(`path escapes the workspace through a symlink: ${rel}`)
      }
      fail(`symlinks are not supported by this tool: ${rel}`)
    }
    current = candidate
  }
  if (!inside(root, current)) fail(`path escapes the workspace: ${rel}`)
  if (mustExist) {
    const real = await fs.realpath(current)
    if (!inside(root, real)) fail(`path escapes the workspace: ${rel}`)
  }
  return current
}

function globRegExp(pattern) {
  let source = "^"
  for (let i = 0; i < pattern.length; i += 1) {
    const char = pattern[i]
    if (char === "*") {
      if (pattern[i + 1] === "*") {
        i += 1
        if (pattern[i + 1] === "/") {
          i += 1
          source += "(?:[^/]+/)*"
        } else {
          source += ".*"
        }
      } else {
        source += "[^/]*"
      }
    } else if (char === "?") {
      source += "[^/]"
    } else if (char === "[") {
      let end = i + 1
      while (end < pattern.length && pattern[end] !== "]") end += 1
      if (end >= pattern.length) fail(`unterminated character class in glob ${JSON.stringify(pattern)}`)
      let body = pattern.slice(i + 1, end)
      if (body.startsWith("!")) body = `^${body.slice(1)}`
      source += `[${body.replace(/\\/g, "\\\\")}]`
      i = end
    } else if (char === "{") {
      let end = i + 1
      let depth = 1
      while (end < pattern.length && depth > 0) {
        if (pattern[end] === "{") depth += 1
        if (pattern[end] === "}") depth -= 1
        end += 1
      }
      if (depth !== 0) fail(`unterminated alternation in glob ${JSON.stringify(pattern)}`)
      const choices = pattern.slice(i + 1, end - 1).split(",")
      source += `(?:${choices.map((choice) => globRegExp(choice).source.slice(1, -1)).join("|")})`
      i = end - 1
    } else {
      source += char.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    }
  }
  return new RegExp(`${source}$`)
}

function globPrefix(pattern) {
  const first = pattern.search(/[*?[{]/)
  const head = first === -1 ? pattern : pattern.slice(0, first)
  const slash = head.lastIndexOf("/")
  return slash === -1 ? "" : head.slice(0, slash)
}

// Enumerate candidates without following symlinks. Every candidate is checked
// afterwards, so an unrelated symlink elsewhere in the walk tree is harmless.
async function walk(root, base) {
  const found = []
  async function recurse(relative) {
    let entries
    try {
      entries = await fs.readdir(path.join(root, relative), { withFileTypes: true })
    } catch (error) {
      if (error && (error.code === "ENOENT" || error.code === "ENOTDIR")) return
      throw error
    }
    for (const entry of entries) {
      const rel = relative ? `${relative}/${entry.name}` : entry.name
      if (RESERVED.has(rel.split("/")[0])) continue
      found.push(rel)
      if (entry.isDirectory()) await recurse(rel)
    }
  }
  await recurse(base)
  return found
}

function withoutDescendants(paths) {
  const set = new Set(paths)
  return paths.filter((rel) => {
    const parts = rel.split("/")
    for (let i = 1; i < parts.length; i += 1) {
      if (set.has(parts.slice(0, i).join("/"))) return false
    }
    return true
  })
}

function isAncestor(parent, child) {
  return child.startsWith(`${parent}/`)
}

function policyMatcher(patterns) {
  const regexes = patterns.map((pattern) => globRegExp(asRel(pattern, "policy pattern", true)))
  return (rel) => regexes.some((regex) => regex.test(rel))
}

function makePolicy(scope) {
  // An empty allow array is meaningful — a role whose view grants nothing
  // may touch nothing — so only a missing or non-array key widens to the
  // default. Falling back on emptiness would invert the narrowest scope
  // into the widest one.
  const allow = Array.isArray(scope.allow) ? scope.allow : ["**"]
  const deny = [
    ...(Array.isArray(scope.deny) ? scope.deny : []),
    ...[...RESERVED].map((item) => `${item}/**`),
    ...RESERVED,
  ]
  return {
    readOnly: scope.read_only === true,
    allowed: policyMatcher(allow),
    denied: policyMatcher(deny),
  }
}

async function readScope(root) {
  const file = path.join(root, ".opencode", "workspace-fs.scope.json")
  try {
    const parsed = JSON.parse(await fs.readFile(file, "utf8"))
    return parsed && typeof parsed === "object" ? parsed : {}
  } catch (error) {
    if (error && error.code === "ENOENT") return {}
    fail(`could not read its scope: ${error.message}`)
  }
}

function checkPolicy(policy, rel) {
  // The refusal never names the path: a role whose view hides tests (the
  // implementer's information barrier) must not learn a hidden path by
  // probing the tool, and no error or result may echo one back.
  if (policy.denied(rel) || !policy.allowed(rel)) {
    fail("a path in this batch is outside this agent's filesystem policy")
  }
}

// A directory selected for move/copy/delete carries its whole subtree. Check
// every descendant so a role cannot bypass a test-path deny by selecting the
// parent, and so no symlink can smuggle an escape into a bulk operation.
async function inspectSubtree(root, abs, rel, policy, counter) {
  counter.value += 1
  if (counter.value > MAX_ITEMS) fail(`selected subtree has more than ${MAX_ITEMS} paths`)
  const entries = await fs.readdir(abs, { withFileTypes: true })
  for (const entry of entries) {
    const childRel = `${rel}/${entry.name}`
    checkPolicy(policy, childRel)
    const childAbs = path.join(abs, entry.name)
    const stat = await fs.lstat(childAbs)
    if (stat.isSymbolicLink()) {
      const target = await fs.realpath(childAbs)
      if (!inside(root, target)) {
        fail(`path escapes the workspace through a symlink: ${childRel}`)
      }
      fail(`symlinks are not supported by this tool: ${childRel}`)
    }
    if (stat.isDirectory()) await inspectSubtree(root, childAbs, childRel, policy, counter)
  }
}

async function validateSource(root, rel, policy) {
  checkPolicy(policy, rel)
  const abs = await resolvedWithin(root, rel, true)
  const stat = await fs.stat(abs)
  if (stat.isDirectory()) {
    await inspectSubtree(root, abs, rel, policy, { value: 0 })
  }
  return { rel, abs, stat }
}

async function expand(root, selector, kind, policy) {
  if (typeof selector !== "string" || selector.length === 0 || selector.length > MAX_SELECTOR_LENGTH) {
    fail("selectors must be non-empty strings of at most 1000 characters")
  }
  if (selector.includes("\0")) fail("selector contains a NUL byte")
  if (kind === "literal") {
    const rel = asRel(selector, "selector")
    const source = await validateSource(root, rel, policy)
    return { kind, selector: rel, prefix: "", matches: [source] }
  }

  let regex
  let prefix = ""
  if (kind === "glob") {
    const rel = asRel(selector, "selector")
    regex = globRegExp(rel)
    prefix = globPrefix(rel)
    if (prefix) await resolvedWithin(root, prefix, false)
  } else if (kind === "regex") {
    // Regex syntax is not a path: backslashes and "." are meaningful here.
    // Matches are still validated as workspace paths before any mutation.
    try {
      regex = new RegExp(selector)
    } catch (error) {
      fail(`invalid regex selector ${JSON.stringify(selector)}: ${error.message}`)
    }
  } else {
    fail(`unknown selector kind: ${kind}`)
  }

  const candidates = withoutDescendants((await walk(root, prefix)).filter((rel) => regex.test(rel)))
  if (candidates.length > MAX_ITEMS) {
    fail(`selector ${JSON.stringify(selector)} matched too many paths (limit ${MAX_ITEMS})`)
  }
  const matches = []
  for (const rel of candidates) matches.push(await validateSource(root, rel, policy))
  if (matches.length === 0) fail(`selector matched no existing path: ${JSON.stringify(selector)}`)
  return { kind, selector, prefix, matches }
}

function suffixFor(match, expansion) {
  if (expansion.kind !== "glob") return match.rel
  const prefix = expansion.prefix
  return prefix && match.rel.startsWith(`${prefix}/`)
    ? match.rel.slice(prefix.length + 1)
    : path.basename(match.rel)
}

function expandTemplate(template, match, suffix) {
  const base = path.basename(match.rel)
  const dot = base.lastIndexOf(".")
  const values = {
    path: match.rel,
    suffix,
    basename: base,
    name: base,
    stem: dot > 0 ? base.slice(0, dot) : base,
    ext: dot > 0 ? base.slice(dot + 1) : "",
  }
  return template.replace(TEMPLATE, (_, key) => values[key])
}

async function targetFor(root, destination, expansion, match, operation, policy) {
  if (typeof destination !== "string" || destination.length === 0) {
    fail(`operation ${operation} requires a destination`)
  }
  const wantsDirectory = destination.endsWith("/")
  const raw = asRel(destination, "destination")
  let target
  if (HAS_TEMPLATE.test(raw)) {
    target = asRel(expandTemplate(raw, match, suffixFor(match, expansion)), "destination")
  } else {
    const stat = await statOrNull(path.join(root, raw))
    const many = expansion.matches.length > 1
    target = many || wantsDirectory || (stat && stat.isDirectory() && operation !== "rename")
      ? path.posix.join(raw, suffixFor(match, expansion))
      : raw
    target = asRel(target, "destination")
  }
  checkPolicy(policy, target)
  return { rel: target, abs: await resolvedWithin(root, target, false) }
}

async function ensureParent(root, absolute, createdDirs) {
  let probe = path.dirname(absolute)
  const missing = []
  while (inside(root, probe)) {
    const stat = await statOrNull(probe)
    if (stat) {
      if (!stat.isDirectory()) fail(`destination parent is not a directory: ${path.relative(root, probe)}`)
      break
    }
    missing.push(probe)
    probe = path.dirname(probe)
  }
  for (const dir of missing.reverse()) {
    await fs.mkdir(dir)
    createdDirs.add(dir)
  }
}

async function copyPath(source, destination) {
  const stat = await fs.stat(source)
  if (stat.isDirectory()) {
    await fs.mkdir(destination, { recursive: true })
    for (const entry of await fs.readdir(source)) {
      await copyPath(path.join(source, entry), path.join(destination, entry))
    }
    return
  }
  await fs.mkdir(path.dirname(destination), { recursive: true })
  await fs.copyFile(source, destination)
}

async function run(root, rawInput) {
  const input = rawInput || {}
  const operation = input.operation
  if (!OPERATIONS.includes(operation)) {
    fail(`unsupported operation ${JSON.stringify(operation)}`)
  }
  if (!Array.isArray(input.selectors) || input.selectors.length === 0) {
    fail("selectors must be a non-empty array")
  }
  if (input.selectors.length > MAX_ITEMS) fail(`at most ${MAX_ITEMS} selectors per batch`)
  const kind = input.selector_kind || "glob"
  if (!KINDS.includes(kind)) fail(`unsupported selector_kind ${JSON.stringify(kind)}`)
  if (operation !== "delete" && (typeof input.destination !== "string" || !input.destination)) {
    fail(`${operation} requires a destination`)
  }
  const policy = makePolicy(await readScope(root))
  if (policy.readOnly) fail("this agent has read-only workspace access")

  // ── Validate the entire batch before touching the workspace ─────────────
  const sources = []
  const seenFrom = new Set()
  for (const selector of input.selectors) {
    const expansion = await expand(root, selector, kind, policy)
    if (operation === "rename" && expansion.matches.length > 1 && !HAS_TEMPLATE.test(input.destination || "")) {
      fail("rename of multiple paths requires a destination template")
    }
    for (const source of expansion.matches) {
      if (seenFrom.has(source.rel)) fail(`duplicate source ${source.rel}`)
      seenFrom.add(source.rel)
      sources.push({ ...source, expansion })
    }
  }
  if (sources.length > MAX_ITEMS) fail(`batch has more than ${MAX_ITEMS} paths`)
  for (let i = 0; i < sources.length; i += 1) {
    for (let j = i + 1; j < sources.length; j += 1) {
      if (isAncestor(sources[i].rel, sources[j].rel)) {
        fail(`source ${sources[j].rel} is inside source ${sources[i].rel}`)
      }
    }
  }

  const plan = []
  const seenTo = new Set()
  for (const source of sources) {
    let to = null
    let toAbs = null
    if (operation !== "delete") {
      const target = await targetFor(root, input.destination, source.expansion, source, operation, policy)
      if (target.rel === source.rel) fail(`source and destination are the same: ${source.rel}`)
      if (seenTo.has(target.rel)) fail(`two sources map to ${target.rel}`)
      seenTo.add(target.rel)
      if (seenFrom.has(target.rel)) fail(`destination is also a source: ${target.rel}`)
      const existing = await statOrNull(target.abs)
      if (existing) fail(`destination already exists: ${target.rel}`)
      for (const other of sources) {
        if (other.stat.isDirectory() && inside(other.abs, target.abs)) {
          fail(`destination ${target.rel} is inside source ${other.rel}`)
        }
      }
      // A parent that is a file is a collision even though the final path is new.
      let probe = path.dirname(target.abs)
      while (inside(root, probe)) {
        const stat = await statOrNull(probe)
        if (stat) {
          if (!stat.isDirectory()) fail(`destination parent is not a directory: ${path.relative(root, probe)}`)
          break
        }
        probe = path.dirname(probe)
      }
      to = target.rel
      toAbs = target.abs
    }
    plan.push({ from: source.rel, fromAbs: source.abs, to, toAbs })
  }
  if (plan.length === 0) fail("the batch is empty")

  // ── Apply with rollback: never leave a half-finished batch ───────────────
  const done = []
  const createdDirs = new Set()
  let backup = null
  let succeeded = false
  try {
    for (const entry of plan) {
      if (entry.toAbs) await ensureParent(root, entry.toAbs, createdDirs)
    }
    for (const entry of plan) {
      if (operation === "delete") {
        if (!backup) backup = await fs.mkdtemp(path.join(os.tmpdir(), "openfactory-bulk-fs-"))
        const saved = path.join(backup, `${done.length}`)
        // Copy, not rename: the workspace mount and /tmp can be different
        // filesystems, and a cross-device rename would fail.
        await copyPath(entry.fromAbs, saved)
        await fs.rm(entry.fromAbs, { recursive: true, force: true })
        done.push({ kind: "delete", saved, original: entry.fromAbs })
      } else if (operation === "copy") {
        await copyPath(entry.fromAbs, entry.toAbs)
        done.push({ kind: "copy", path: entry.toAbs })
      } else {
        await fs.rename(entry.fromAbs, entry.toAbs)
        done.push({ kind: "move", from: entry.toAbs, to: entry.fromAbs })
      }
    }
    succeeded = true
  } catch (error) {
    const rollbackErrors = []
    for (const step of done.reverse()) {
      try {
        if (step.kind === "delete") await copyPath(step.saved, step.original)
        else if (step.kind === "copy") await fs.rm(step.path, { recursive: true, force: true })
        else await fs.rename(step.from, step.to)
      } catch (undo) {
        rollbackErrors.push(undo.message)
      }
    }
    for (const dir of [...createdDirs].reverse()) {
      try {
        await fs.rmdir(dir)
      } catch (_) {
        // Non-empty or already gone; reversed steps removed their contents.
      }
    }
    const detail = rollbackErrors.length ? `; rollback errors: ${rollbackErrors.join("; ")}` : ""
    fail(`failed atomically: ${error.message}${detail}`)
  } finally {
    if (backup) await fs.rm(backup, { recursive: true, force: true }).catch(() => {})
  }

  const changes = plan.map((entry) => ({ from: entry.from, to: entry.to }))
  return { content: JSON.stringify({ status: "ok", operation, count: plan.length, changes }) }
}

export default Plugin.define({
  id: "openfactory-workspace-fs",
  async setup(ctx) {
    const root = path.resolve(ctx.location.directory)
    await ctx.tool.transform((editor) => {
      editor.add({
        name: TOOL,
        description:
          "Bulk move, copy, delete, or rename workspace files with glob (including **/*.*), regex, or literal selectors. The whole batch is validated before anything changes, and any invalid path, escape, collision, or missing file fails atomically with a reason. Paths are relative to the checked out workspace.",
        options: { namespace: NAMESPACE, permission: TOOL_NAME, codemode: false },
        input: {
          type: "object",
          additionalProperties: false,
          required: ["operation", "selectors"],
          properties: {
            operation: { type: "string", enum: OPERATIONS },
            selectors: { type: "array", minItems: 1, items: { type: "string", minLength: 1 } },
            selector_kind: { type: "string", enum: KINDS, default: "glob" },
            destination: { type: "string", minLength: 1 },
          },
        },
        execute: async (rawInput) => run(root, rawInput),
      })
    })
  },
})
