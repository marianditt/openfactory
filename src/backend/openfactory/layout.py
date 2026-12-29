"""The workspace layout contract: the root ``apps:`` registry.

A repository that wants OpenFactory's workflows declares its layout in a
root ``openfactory.yaml`` under ``apps:`` — one entry per app, each naming
the directory that owns the app's source (``path``, under the physical
source root ``src/``) and the repo-relative globs that name the app's test
files (``tests``). There is no language field: the globs encode the
toolchain's convention, so colocated Go/TS test files (globs inside the
app's own path) and separate Python-style test roots are equally valid.

The registry is the one place that decides which paths are source and
which are test, so it is validated, never trusted. Loading it fails
loudly — naming the app path and the offending glob — when a declared app
does not exist, when two declarations overlap (one path claimed by two
apps), or when a path under the source root is mapped by no app. A
workspace without the manifest is no contract at all: it loads as an empty
registry, nothing is validated, and every path classifies as an ordinary
repo file.

The same goes for a root ``openfactory.yaml`` that belongs to some other
tool: only a file that declares OpenFactory's ``apiVersion`` or carries an
``apps:`` mapping is the layout manifest, so OpenFactory never guesses a
foreign file into its registry.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Literal

import yaml

# The version marker and manifest filename are the factory's own; the
# layout manifest is a *repository's* file that shares them deliberately.
from .manifest import MANIFEST_VERSION
from .paths import MANIFEST_NAME

# The physical source root of the contract: every app declares a path
# under it, and every file under it must classify as source or test.
SOURCE_ROOT = "src"

# How a path classifies. `None` is an ordinary repo file — outside every
# app path and matched by no test glob.
PathKind = Literal["source", "test"]

# Directories the classifier never walks into: git metadata, not content.
_SKIP_DIRS = {".git"}

# How many offending paths one error lists before folding the rest away.
_LISTING_LIMIT = 10

# Characters that make a path component a pattern rather than a literal.
_WILDCARDS = "*?[{"

# The keys one app entry may carry. Everything else is a misunderstanding
# of the schema — there is no language field to declare.
_APP_KEYS = {"path", "tests"}


class LayoutError(RuntimeError):
    """A workspace that does not conform to its declared layout.

    The message names the app path and the offending glob (or path), so a
    human can fix the manifest or the tree without spelunking.
    """


@dataclass(frozen=True)
class AppLayout:
    """One entry of the ``apps:`` registry, as declared."""

    name: str
    path: str
    tests: tuple[str, ...]

    def owns_source(self, rel: str) -> bool:
        """Whether ``rel`` is a source file of this app (its path, not tests)."""
        return rel.startswith(self.path + "/")

    def test_glob(self, rel: str) -> str | None:
        """The first declared glob that names ``rel``, if any."""
        for glob in self.tests:
            if _glob_match(glob, rel):
                return glob
        return None


@dataclass(frozen=True)
class ClassifiedPath:
    """How the registry classifies one repo-relative path."""

    kind: PathKind
    app: str


@dataclass(frozen=True)
class Layout:
    """A validated ``apps:`` registry."""

    apps: tuple[AppLayout, ...]

    def app(self, name: str) -> AppLayout | None:
        """The declared app with this registry key, if any."""
        return next((item for item in self.apps if item.name == name), None)

    def classify(self, path: str | Path) -> ClassifiedPath | None:
        """Classify one path as source or test; ``None`` for an ordinary file.

        A test glob wins over an app path, so colocated test files — inside
        their own app's source tree — classify as tests. Callers pass a
        validated layout, so at most one app ever claims a path.
        """
        rel = _as_rel(path)
        if not rel:
            return None
        for app in self.apps:
            if app.test_glob(rel) is not None:
                return ClassifiedPath(kind="test", app=app.name)
        for app in self.apps:
            if app.owns_source(rel):
                return ClassifiedPath(kind="source", app=app.name)
        return None


# ── glob matching ──────────────────────────────────────────────────────────
#
# Globs are repo-relative paths with `*` (any run of characters within one
# segment), `?` (one character within one segment), `**` (crossing segments:
# `a/**` everything below `a`, `**/x` x at any depth), `[...]` classes, and
# `{a,b}` alternation. Nothing crosses a `/` except `**`, so `tests/*` names
# exactly the top level of `tests/` — the conventions people already expect.


def _compile(variant: str) -> re.Pattern[str]:
    """Translate one brace-free glob into a path regex."""
    out: list[str] = []
    index = 0
    length = len(variant)
    while index < length:
        char = variant[index]
        if char == "*":
            if variant[index : index + 2] == "**":
                if variant[index + 2 : index + 3] == "/":
                    # A whole `**/` segment may match zero or more directories.
                    out.append("(?:[^/]+/)*")
                    index += 3
                else:
                    # Trailing (or embedded) `**` crosses separators freely.
                    out.append(".*")
                    index += 2
            else:
                out.append("[^/]*")
                index += 1
        elif char == "?":
            out.append("[^/]")
            index += 1
        elif char == "[":
            closing = _class_end(variant, index)
            if closing is None:
                out.append(re.escape(char))
                index += 1
            else:
                out.append(_translate_class(variant[index : closing + 1]))
                index = closing + 1
        else:
            out.append(re.escape(char))
            index += 1
    return re.compile("".join(out) + r"\Z")


def _class_end(variant: str, start: int) -> int | None:
    """The index of the `]` closing the class at ``start``, if it closes."""
    index = start + 1
    if index < len(variant) and variant[index] in "!^":
        index += 1
    if index < len(variant) and variant[index] == "]":
        index += 1
    while index < len(variant) and variant[index] != "]":
        index += 1
    return index if index < len(variant) else None


def _translate_class(token: str) -> str:
    body = token[1:-1].replace("\\", "\\\\")
    if body.startswith(("!", "^")):
        return "[^" + body[1:] + "]"
    return "[" + body + "]"


@cache
def _compiled_variants(glob: str) -> tuple[re.Pattern[str], ...]:
    return tuple(_compile(variant) for variant in _expand_braces(glob))


def _glob_match(glob: str, rel: str) -> bool:
    return any(pattern.match(rel) for pattern in _compiled_variants(glob))


def _brace_error(pattern: str) -> str | None:
    """Why the braces in ``pattern`` are malformed, if they are."""
    depth = 0
    start = -1
    for index, char in enumerate(pattern):
        if char == "{":
            if depth == 0:
                start = index
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                return "a '}' without a matching '{'"
            if depth == 0 and not pattern[start + 1 : index]:
                return "an empty '{...}' alternation"
    if depth > 0:
        return "a '{' without a matching '}'"
    return None


def _reversed_range(body: str) -> str | None:
    """The first range in a class body that runs backwards, if any."""
    if body.startswith(("!", "^")):
        body = body[1:]
    index = 0
    while index + 2 < len(body):
        if body[index + 1] != "-":
            index += 1
            continue
        low, high = body[index], body[index + 2]
        if low > high:
            return f"a reversed character range '{low}-{high}'"
        index += 3
    return None


def _range_error(variant: str) -> str | None:
    """Why a character class in the brace-free glob is malformed, if one is."""
    start = variant.find("[")
    while start >= 0:
        end = _class_end(variant, start)
        if end is not None:
            error = _reversed_range(variant[start + 1 : end])
            if error:
                return error
            start = end
        start = variant.find("[", start + 1)
    return None


def glob_error(pattern: str) -> str | None:
    """Why ``pattern`` is not a well-formed glob, if it is not."""
    brace = _brace_error(pattern)
    if brace:
        return brace
    errors = (_range_error(variant) for variant in _expand_braces(pattern))
    return next((error for error in errors if error), None)


def _expand_braces(pattern: str) -> list[str]:
    """Expand ``{a,b}`` alternatives; nested braces expand recursively."""
    start = pattern.find("{")
    if start == -1:
        return [pattern]
    end = _closing_brace(pattern, start)
    expanded: list[str] = []
    for part in _alternatives(pattern[start + 1 : end]):
        expanded.extend(_expand_braces(pattern[:start] + part + pattern[end + 1 :]))
    return expanded


def _closing_brace(pattern: str, start: int) -> int:
    """The index of the `}` closing the `{` at ``start``, or -1."""
    depth = 0
    for index in range(start, len(pattern)):
        if pattern[index] == "{":
            depth += 1
        elif pattern[index] == "}":
            depth -= 1
            if depth == 0:
                return index
    return -1


def _alternatives(body: str) -> list[str]:
    """Split a brace body at its own commas, not those of nested braces."""
    parts: list[str] = []
    level = 0
    current: list[str] = []
    for char in body:
        if char == "{":
            level += 1
        elif char == "}":
            level -= 1
        if char == "," and level == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return parts


@cache
def _segment_pattern(segment: str) -> re.Pattern[str]:
    return _compile(segment)


def _segment_matches(segment: str, literal: str) -> bool:
    """Whether one glob segment can match the literal segment ``literal``."""
    return _segment_pattern(segment).fullmatch(literal) is not None


def _affixes(segment: str) -> tuple[str, str]:
    """The literal text before the first and after the last wildcard."""
    first = len(segment)
    last = -1
    for index, char in enumerate(segment):
        if char in _WILDCARDS:
            first = min(first, index)
            last = index
    if last < 0:
        return segment, ""
    return segment[:first], segment[last + 1 :]


def _affixes_compatible(one: str, two: str) -> bool:
    """Whether two wildcard segments can plausibly match a common string.

    A conservative shape test — literal heads and tails that cannot agree
    cannot share a match — so two exact files in one directory are never
    reported as overlapping merely for sharing it.
    """
    head_one, tail_one = _affixes(one)
    head_two, tail_two = _affixes(two)
    heads = head_one.startswith(head_two) or head_two.startswith(head_one)
    tails = tail_one.endswith(tail_two) or tail_two.endswith(tail_one)
    return heads and tails


def _segments_compatible(one: str, two: str) -> bool:
    """Whether two glob segments can match at least one common string."""
    wild_one = any(char in one for char in _WILDCARDS)
    wild_two = any(char in two for char in _WILDCARDS)
    if not wild_one and not wild_two:
        return one == two
    if wild_one and not wild_two:
        return _segment_matches(one, two)
    if wild_two and not wild_one:
        return _segment_matches(two, one)
    return _affixes_compatible(one, two)


def _can_claim_under(variant: str, path: str) -> bool:
    """Whether the brace-free glob can match any path under the directory.

    The glob must still have segments left once the directory's own are
    consumed — a glob that names exactly the directory (``src/*`` against
    ``src/two``) matches files beside it, never below it, and globs name
    files.
    """
    vsegs = variant.split("/")
    psegs = path.split("/")
    index = 0
    for segment in psegs:
        if index >= len(vsegs):
            return False
        if vsegs[index] == "**":
            return True
        if not _segment_matches(vsegs[index], segment):
            return False
        index += 1
    return index < len(vsegs)


@cache
def _segments_overlap(
    one: tuple[str, ...], two: tuple[str, ...]
) -> bool:
    """Whether two segment sequences can both match at least one path.

    A `**` segment may absorb zero or more of the other side's segments,
    mirroring the matcher: `**/x` matches `x` at any depth, `a/**`
    everything below `a`.
    """
    if not one and not two:
        return True
    if one and one[0] == "**":
        return _absorbs(one, two)
    if two and two[0] == "**":
        return _absorbs(two, one)
    if not one or not two or not _segments_compatible(one[0], two[0]):
        return False
    return _segments_overlap(one[1:], two[1:])


def _absorbs(deep: tuple[str, ...], other: tuple[str, ...]) -> bool:
    """The overlap when ``deep`` starts with `**`."""
    return _segments_overlap(deep[1:], other) or (
        bool(other) and _segments_overlap(deep, other[1:])
    )


def _globs_overlap(one: str, two: str) -> bool:
    return _segments_overlap(tuple(one.split("/")), tuple(two.split("/")))


# ── path normalization ─────────────────────────────────────────────────────


def _as_rel(path: str | Path) -> str:
    """Normalize to a repo-relative posix path string; ``""`` when unusable."""
    text = str(path).strip()
    if not text:
        return ""
    pure = PurePosixPath(text)
    if pure.is_absolute():
        return ""
    parts = [part for part in pure.parts if part not in (".", "")]
    if any(part == ".." for part in parts):
        return ""
    return "/".join(parts)


# ── manifest parsing ───────────────────────────────────────────────────────


def _globs_of(app: AppLayout) -> str:
    return ", ".join(f"'{glob}'" for glob in app.tests) if app.tests else "none"


def _app_entry(name: object, entry: object) -> AppLayout:
    """Parse and validate one ``apps:`` entry."""
    if not isinstance(name, str) or not name.strip():
        raise LayoutError(f"the apps registry has a non-name key {name!r}")
    label = name.strip()
    if not isinstance(entry, dict):
        raise LayoutError(f"app {label!r} must be a mapping of 'path' and 'tests'")
    unknown = sorted(set(entry) - _APP_KEYS)
    if unknown:
        raise LayoutError(
            f"app {label!r} carries unknown key(s) {', '.join(unknown)}; an app "
            "declares 'path' and 'tests' only — there is no language field, the "
            "test globs encode the toolchain's convention"
        )
    if "path" not in entry:
        raise LayoutError(f"app {label!r} declares no 'path'")
    if "tests" not in entry:
        raise LayoutError(f"app {label!r} declares no 'tests'")
    path = _declared_path(label, entry["path"])
    tests_raw = entry["tests"]
    if not isinstance(tests_raw, list):
        raise LayoutError(
            f"app {label!r} declares non-list 'tests' {tests_raw!r}; the tests are "
            "a list of repo-relative globs"
        )
    tests = tuple(_declared_glob(label, glob) for glob in tests_raw)
    return AppLayout(name=label, path=path, tests=tests)


def _check_literal_parts(app: str, value: str, parts: list[str]) -> None:
    if any(part == ".." for part in parts):
        raise LayoutError(
            f"app {app!r} declares the path {value!r}, which escapes the repository"
        )
    if any(any(char in part for char in _WILDCARDS) for part in parts):
        raise LayoutError(
            f"app {app!r} declares the path {value!r}; an app path is a literal "
            "directory"
        )


def _declared_path(app: str, value: object) -> str:
    if not isinstance(value, str):
        raise LayoutError(f"app {app!r} declares a non-string path {value!r}")
    text = value.strip()
    if not text:
        raise LayoutError(f"app {app!r} declares an empty path")
    pure = PurePosixPath(text)
    if pure.is_absolute():
        raise LayoutError(
            f"app {app!r} declares the absolute path {value!r}; paths are repo-relative"
        )
    parts = [part for part in pure.parts if part != "."]
    _check_literal_parts(app, value, parts)
    rel = "/".join(parts)
    if not parts:
        raise LayoutError(f"app {app!r} declares the repository root as its path")
    if parts[0] != SOURCE_ROOT or len(parts) < 2:
        raise LayoutError(
            f"app {app!r} declares the path {rel!r}; an app path lives under the "
            f"source root {SOURCE_ROOT!r}, like {SOURCE_ROOT + '/' + app!r}"
        )
    return rel


def _declared_glob(app: str, value: object) -> str:
    if not isinstance(value, str):
        raise LayoutError(
            f"app {app!r} declares a non-string test glob {value!r}; the tests are "
            "a list of repo-relative globs"
        )
    text = value.strip()
    if not text:
        raise LayoutError(f"app {app!r} declares an empty test glob")
    if text.endswith("/"):
        raise LayoutError(
            f"app {app!r} declares the test glob {value!r}; globs name files, not "
            "directories"
        )
    brace = _brace_error(text)
    if brace:
        raise LayoutError(
            f"app {app!r} declares the test glob {value!r}, which has {brace}"
        )
    for variant in _expand_braces(text):
        pure = PurePosixPath(variant)
        if pure.is_absolute():
            raise LayoutError(
                f"app {app!r} declares the test glob {value!r}; globs are repo-relative"
            )
        if any(part == ".." for part in pure.parts):
            raise LayoutError(
                f"app {app!r} declares the test glob {value!r}, which escapes the "
                "repository"
            )
    return text


# ── contract validation ────────────────────────────────────────────────────


def _check_paths_declared_once(apps: tuple[AppLayout, ...]) -> None:
    ordered = sorted(apps, key=lambda app: app.path)
    for first, second in zip(ordered, ordered[1:], strict=False):
        if second.path == first.path or second.path.startswith(first.path + "/"):
            raise LayoutError(
                f"apps {first.name!r} ({first.path}) and {second.name!r} "
                f"({second.path}) declare overlapping paths; every source path "
                "belongs to exactly one app"
            )


def _check_apps_exist(root: Path, apps: tuple[AppLayout, ...]) -> None:
    for app in apps:
        target = root / app.path
        if not target.exists():
            raise LayoutError(
                f"app {app.name!r} declares the path {app.path!r}, which does not "
                f"exist in the workspace (declared test globs: {_globs_of(app)})"
            )
        if not target.is_dir():
            raise LayoutError(
                f"app {app.name!r} declares the path {app.path!r}, which is not a "
                f"directory in the workspace (declared test globs: {_globs_of(app)})"
            )


def _check_globs_declared_once(apps: tuple[AppLayout, ...]) -> None:
    """No test glob may claim another app's tree or a shared file.

    A glob may point into its own app's path — colocated Go/TS tests — or
    outside every app path, a separate test root. Pointing into another
    app's tree claims that app's source as tests, and two apps' globs
    claiming one file leave the file's owner undecided: both fail here,
    statically, even before any such file exists.
    """
    for index, app_a in enumerate(apps):
        for app_b in apps[index + 1 :]:
            _check_claims(app_a, app_b)
            _check_claims(app_b, app_a)
            _check_no_shared_file(app_a, app_b)


def _variants(app: AppLayout) -> list[tuple[str, str]]:
    """Each declared test glob beside each of its brace-free forms."""
    return [(glob, variant) for glob in app.tests for variant in _expand_braces(glob)]


def _check_claims(claimant: AppLayout, other: AppLayout) -> None:
    for glob, variant in _variants(claimant):
        if _can_claim_under(variant, other.path):
            raise LayoutError(
                f"app {claimant.name!r} ({claimant.path}) declares the test glob "
                f"'{glob}', which claims paths under the source path of app "
                f"{other.name!r} ({other.path}); a test glob may point into "
                "its own app's path or outside every app path"
            )


def _check_no_shared_file(app_a: AppLayout, app_b: AppLayout) -> None:
    for glob_a, variant_a in _variants(app_a):
        for glob_b, variant_b in _variants(app_b):
            if _globs_overlap(variant_a, variant_b):
                raise LayoutError(
                    f"apps {app_a.name!r} ({app_a.path}) and {app_b.name!r} "
                    f"({app_b.path}) declare overlapping test globs '{glob_a}' "
                    f"and '{glob_b}'; every test file belongs to exactly one app"
                )


def _workspace_files(root: Path) -> list[str]:
    """Every file under ``root``, repo-relative, in a deterministic order."""
    files: list[str] = []
    for base, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(entry for entry in dirs if entry not in _SKIP_DIRS)
        for name in names:
            files.append(str(Path(base, name).relative_to(root)))
    return sorted(files)


def _listing(items: list[str]) -> str:
    head = "\n".join(f"- {item}" for item in items[:_LISTING_LIMIT])
    if len(items) > _LISTING_LIMIT:
        head += f"\n- … and {len(items) - _LISTING_LIMIT} more"
    return head


def _check_workspace(root: Path, layout: Layout) -> None:
    """Classify every file in the tree against the declared registry."""
    claimed_twice: list[str] = []
    cross_claimed: list[str] = []
    unmapped: list[str] = []
    for rel in _workspace_files(root):
        claims = [(app, app.test_glob(rel)) for app in layout.apps]
        claims = [(app, glob) for app, glob in claims if glob is not None]
        if len(claims) > 1:
            claimed_twice.append(_double_claim(rel, claims))
        elif claims:
            if crossing := _cross_claim(rel, claims[0][0], layout):
                cross_claimed.append(crossing)
        elif _is_unmapped(rel, layout):
            unmapped.append(rel)
    _raise_misplaced(claimed_twice, cross_claimed)
    if unmapped:
        _raise_unmapped(unmapped, layout)


def _double_claim(rel: str, claims: list[tuple[AppLayout, str]]) -> str:
    (first, glob_a), (second, glob_b) = claims[0], claims[1]
    return (
        f"{rel}: a test of app {first.name!r} ({first.path}, glob "
        f"'{glob_a}') and of app {second.name!r} ({second.path}, glob "
        f"'{glob_b}')"
    )


def _cross_claim(rel: str, app: AppLayout, layout: Layout) -> str | None:
    owner = next((other for other in layout.apps if other.owns_source(rel)), None)
    if owner is None or owner.name == app.name:
        return None
    return (
        f"{rel}: claimed as a test of app {app.name!r} ({app.path}) but "
        f"lying under the source path of app {owner.name!r} "
        f"({owner.path})"
    )


def _is_unmapped(rel: str, layout: Layout) -> bool:
    """For a file no test glob claims: under the source root it must still be
    some app's source."""
    return rel.startswith(SOURCE_ROOT + "/") and not any(
        app.owns_source(rel) for app in layout.apps
    )


def _raise_misplaced(claimed_twice: list[str], cross_claimed: list[str]) -> None:
    if claimed_twice:
        raise LayoutError(
            "the apps registry declares overlapping test globs; every test file "
            "belongs to exactly one app:\n" + _listing(claimed_twice)
        )
    if cross_claimed:
        raise LayoutError(
            "test globs claim other apps' source files; a test glob may point into "
            "its own app's path or outside every app path:\n" + _listing(cross_claimed)
        )


def _raise_unmapped(unmapped: list[str], layout: Layout) -> None:
    declared = ", ".join(app.path for app in layout.apps) or "none"
    raise LayoutError(
        f"no app maps the paths below under the source root '{SOURCE_ROOT}/'; "
        "every path under it must classify as the source or a test of exactly "
        "one app — declare the app that owns each path, or, if it is a test "
        f"file, the glob that names it (declared app paths: {declared}):\n"
        + _listing(unmapped)
    )


def _adopts_the_contract(raw: dict) -> bool:
    """Whether this ``openfactory.yaml`` is OpenFactory's layout manifest.

    A repository root may legitimately hold an ``openfactory.yaml`` that
    belongs to another tool; the contract is adopted only by a version
    marker in our namespace — right or wrong, such a file is ours and a
    wrong version fails loudly — or by an ``apps:`` mapping a file with no
    version marker carries. Anything else is left alone.
    """
    version = raw.get("apiVersion")
    if isinstance(version, str) and version.startswith("openfactory/"):
        return True
    if version is not None:
        return False
    return isinstance(raw.get("apps"), dict)


def glob_matches(glob: str, path: str | Path) -> bool:
    """Whether one declared glob names this repo-relative path.

    The same matcher the registry classifies with, exposed for the
    per-role views: a view's bounds are declared globs, so what a role
    may see and what it may touch are decided by exactly the rules
    ``Layout.classify`` applies.
    """
    return _glob_match(glob, _as_rel(path))


def parse_layout(root: Path | str) -> Layout:
    """Read and parse the root ``apps:`` registry without judging the tree.

    ``load_layout`` validates the registry against the workspace at
    ``prepare`` — before any agent sees it. Everything after that point
    (a send deriving a role's view, a copy-back validating a role's
    changes) re-reads the same file and needs the registry alone: it must
    not re-judge a tree the run itself is mid-way through changing.
    Parsing keeps every rule the manifest's own shape must obey — the
    version marker, the known keys, well-formed entries — and skips only
    the checks that compare the registry with the tree.
    """
    manifest = Path(root) / MANIFEST_NAME
    if not manifest.is_file():
        return Layout(apps=())
    try:
        raw = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise LayoutError(f"could not read {MANIFEST_NAME}: {exc}") from exc
    if not isinstance(raw, dict) or not _adopts_the_contract(raw):
        return Layout(apps=())
    apps_raw = _apps_mapping(raw)
    return Layout(apps=tuple(_app_entry(name, entry) for name, entry in apps_raw.items()))


def _apps_mapping(raw: dict) -> dict:
    """The manifest's ``apps:`` mapping, once its own shape is checked."""
    version = raw.get("apiVersion")
    if version is not None and version != MANIFEST_VERSION:
        raise LayoutError(
            f"{MANIFEST_NAME} has apiVersion {version!r}; expected {MANIFEST_VERSION!r}"
        )
    unknown = sorted(set(raw) - {"apiVersion", "apps"})
    if unknown:
        raise LayoutError(
            f"{MANIFEST_NAME} carries unknown key(s) {', '.join(unknown)}; the "
            "layout manifest declares apiVersion and apps"
        )
    apps_raw = raw.get("apps")
    if apps_raw is None:
        apps_raw = {}
    if not isinstance(apps_raw, dict):
        raise LayoutError(
            "the apps registry must be a mapping of app name to its 'path' and 'tests'"
        )
    return apps_raw


def load_layout(root: Path | str) -> Layout:
    """Load and validate the root ``apps:`` registry of a workspace.

    The registry is read from ``openfactory.yaml`` at the workspace root
    and validated against the tree it describes: every declared app must
    exist, declarations may not overlap, and every path under the source
    root must classify as the source or a test of exactly one app. Anything
    that does not hold fails with a `LayoutError` naming the app path and
    the offending glob — a run stops at ``prepare``, before any agent sees
    the workspace.
    """
    layout = parse_layout(root)
    if not layout.apps:
        return layout
    root_path = Path(root)
    _check_paths_declared_once(layout.apps)
    _check_apps_exist(root_path, layout.apps)
    _check_globs_declared_once(layout.apps)
    _check_workspace(root_path, layout)
    return layout
