package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path"
	"regexp"
	"slices"
	"strings"
)

const maxFiles = 2000

const bulkName = "bulk_files"

const bulkDescription = "Move, copy, or delete many workspace files at once. " +
	"Selectors are workspace-relative globs (including **), regular expressions, or literal paths. " +
	"A destination ending in \"/\" keeps each file's name below it; {path}, {suffix}, {name}, {stem}, and {ext} " +
	"build a new path per file, which is also how to rename. " +
	"The whole batch is checked first and applied completely or not at all."

var bulkSchema = json.RawMessage(`{
  "type": "object",
  "additionalProperties": false,
  "required": ["operation", "selectors"],
  "properties": {
    "operation": {"type": "string", "enum": ["move", "copy", "delete"]},
    "selectors": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
    "selector_kind": {"type": "string", "enum": ["glob", "regex", "literal"], "default": "glob"},
    "destination": {"type": "string", "minLength": 1}
  }
}`)

func bulkTool(ws *workspace) tool {
	return tool{bulkName, bulkDescription, bulkSchema, func(arguments json.RawMessage) (string, error) {
		var b batch
		if err := json.Unmarshal(arguments, &b); err != nil {
			return "", fmt.Errorf("invalid arguments: %w", err)
		}
		changes, err := ws.apply(b)
		if err != nil {
			return "", err
		}
		body, err := json.Marshal(map[string]any{"operation": b.Operation, "changes": changes})
		return string(body), err
	}}
}

var errOutsideScope = errors.New("a path in this batch is outside the paths your role may change")

// scope is the policy the factory generates for one role.
type scope struct {
	allow, deny []*regexp.Regexp
}

func loadScope(name string) (*scope, error) {
	body, err := os.ReadFile(name) //nolint:gosec // the factory passes the path
	if err != nil {
		return nil, err
	}
	var raw struct {
		Allow []string `json:"allow"`
		Deny  []string `json:"deny"`
	}
	if err := json.Unmarshal(body, &raw); err != nil {
		return nil, fmt.Errorf("scope file: %w", err)
	}
	result := &scope{}
	for _, part := range []struct {
		globs []string
		into  *[]*regexp.Regexp
	}{{raw.Allow, &result.allow}, {raw.Deny, &result.deny}} {
		for _, glob := range part.globs {
			matcher, err := compileGlob(glob)
			if err != nil {
				return nil, fmt.Errorf("scope file: %w", err)
			}
			*part.into = append(*part.into, matcher)
		}
	}
	return result, nil
}

func (s *scope) permits(name string) bool {
	matches := func(matcher *regexp.Regexp) bool { return matcher.MatchString(name) }
	return slices.ContainsFunc(s.allow, matches) && !slices.ContainsFunc(s.deny, matches)
}

type batch struct {
	Operation   string   `json:"operation"`
	Selectors   []string `json:"selectors"`
	Kind        string   `json:"selector_kind"`
	Destination string   `json:"destination"`
}

type change struct {
	From string `json:"from"`
	To   string `json:"to,omitempty"`
}

// workspace applies batches below root. os.Root refuses every path that leaves
// the directory, through ".." or through a symlink.
type workspace struct {
	root  *os.Root
	scope *scope
}

// apply checks the whole batch, then performs it, undoing everything on error.
func (w *workspace) apply(b batch) ([]change, error) {
	plan, err := w.plan(b)
	if err != nil {
		return nil, err
	}
	var undo undoLog
	for _, c := range plan {
		if err := w.perform(b.Operation, c, &undo); err != nil {
			return nil, undo.rollBack(err)
		}
	}
	if b.Operation != "copy" {
		w.pruneEmptied(plan)
	}
	return plan, nil
}

// undoLog holds the steps that revert what a batch has done so far.
type undoLog []func() error

func (u undoLog) rollBack(cause error) error {
	for _, step := range slices.Backward(u) {
		if err := step(); err != nil {
			cause = fmt.Errorf("%w; undoing the batch also failed: %w", cause, err)
		}
	}
	return fmt.Errorf("nothing was changed: %w", cause)
}

// perform applies one change and records how to revert it.
func (w *workspace) perform(operation string, c change, undo *undoLog) error {
	if operation != "delete" {
		created, err := w.makeParents(c.To)
		*undo = append(*undo, func() error { return w.removeDirs(created) })
		if err != nil {
			return err
		}
	}
	if operation == "move" {
		if err := w.root.Rename(c.From, c.To); err != nil {
			return err
		}
		*undo = append(*undo, func() error { return w.root.Rename(c.To, c.From) })
		return nil
	}
	body, mode, err := w.read(c.From)
	if err != nil {
		return err
	}
	if operation == "copy" {
		if err := w.write(c.To, body, mode); err != nil {
			return err
		}
		*undo = append(*undo, func() error { return w.root.Remove(c.To) })
		return nil
	}
	if err := w.root.Remove(c.From); err != nil {
		return err
	}
	*undo = append(*undo, func() error { return w.write(c.From, body, mode) })
	return nil
}

// plan resolves every selector to files and every file to its destination.
func (w *workspace) plan(b batch) ([]change, error) {
	if err := b.validate(); err != nil {
		return nil, err
	}
	files, err := regularFiles(w.root)
	if err != nil {
		return nil, err
	}
	var plan []change
	sources, targets := map[string]bool{}, map[string]bool{}
	for _, selector := range b.Selectors {
		matches, prefix, err := selectFiles(files, selector, b.Kind)
		if err != nil {
			return nil, err
		}
		for _, name := range matches {
			if !w.scope.permits(name) {
				return nil, errOutsideScope
			}
			if sources[name] {
				continue // two selectors may overlap
			}
			sources[name] = true
			c, err := w.change(b.Destination, name, prefix, targets)
			if err != nil {
				return nil, err
			}
			plan = append(plan, c)
		}
	}
	if len(plan) > maxFiles {
		return nil, fmt.Errorf("the batch has %d files; the limit is %d", len(plan), maxFiles)
	}
	return plan, nil
}

// validate checks what a batch asks for, before any file is looked at.
func (b batch) validate() error {
	if !slices.Contains([]string{"move", "copy", "delete"}, b.Operation) {
		return fmt.Errorf("unknown operation %q", b.Operation)
	}
	if len(b.Selectors) == 0 {
		return errors.New("at least one selector is required")
	}
	if (b.Operation == "delete") != (b.Destination == "") {
		return errors.New("move and copy need a destination, and delete takes none")
	}
	return nil
}

// change is what happens to one file. targets holds the destinations already
// taken by the batch, and gains this one.
func (w *workspace) change(destination, name, prefix string, targets map[string]bool) (change, error) {
	c := change{From: name}
	if destination == "" {
		return c, nil
	}
	to, err := w.target(destination, name, prefix)
	if err != nil {
		return change{}, err
	}
	if targets[to] {
		return change{}, fmt.Errorf("two files map to %s", to)
	}
	targets[to] = true
	c.To = to
	return c, nil
}

// regularFiles lists every regular file. Symlinks are never followed nor listed.
func regularFiles(root *os.Root) ([]string, error) {
	var names []string
	err := fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, err error) error {
		if err == nil && entry.Type().IsRegular() {
			names = append(names, name)
		}
		return err
	})
	return names, err
}

// selectFiles returns the files one selector names, and the directory their
// relative names start at. A directory selects every file below it.
func selectFiles(files []string, selector, kind string) ([]string, string, error) {
	var matcher *regexp.Regexp
	var prefix string
	var err error
	clean := path.Clean(selector)
	switch kind {
	case "", "glob":
		prefix = globPrefix(clean)
		matcher, err = compileGlob(clean)
	case "regex":
		matcher, err = regexp.Compile(selector)
	case "literal":
		prefix = strings.TrimPrefix(path.Dir(clean), ".")
		matcher, err = regexp.Compile("^" + regexp.QuoteMeta(clean) + "$")
	default:
		err = fmt.Errorf("unknown selector kind %q", kind)
	}
	if err != nil {
		return nil, "", err
	}
	var matches []string
	for _, name := range files {
		for candidate := name; candidate != "."; candidate = path.Dir(candidate) {
			if matcher.MatchString(candidate) {
				matches = append(matches, name)
				break
			}
		}
	}
	if len(matches) == 0 {
		return nil, "", fmt.Errorf("no file matches %q", selector)
	}
	return matches, prefix, nil
}

// target is where one file goes. It must be new, and inside the scope.
func (w *workspace) target(destination, name, prefix string) (string, error) {
	suffix := strings.TrimPrefix(strings.TrimPrefix(name, prefix), "/")
	base, ext := path.Base(name), path.Ext(name)
	to := strings.NewReplacer(
		"{path}", name, "{suffix}", suffix, "{name}", base,
		"{stem}", strings.TrimSuffix(base, ext), "{ext}", strings.TrimPrefix(ext, "."),
	).Replace(destination)
	if strings.HasSuffix(destination, "/") {
		to += suffix
	} else if info, err := w.root.Stat(to); err == nil && info.IsDir() {
		to += "/" + suffix
	}
	to = path.Clean(to)
	if !fs.ValidPath(to) || to == "." {
		return "", fmt.Errorf("the destination must be a path inside the workspace: %q", destination)
	}
	if !w.scope.permits(to) {
		return "", errOutsideScope
	}
	if _, err := w.root.Lstat(to); err == nil {
		return "", fmt.Errorf("%s already exists", to)
	} else if !errors.Is(err, fs.ErrNotExist) {
		return "", err
	}
	return to, nil
}

func (w *workspace) read(name string) ([]byte, fs.FileMode, error) {
	info, err := w.root.Stat(name)
	if err != nil {
		return nil, 0, err
	}
	body, err := w.root.ReadFile(name)
	return body, info.Mode().Perm(), err
}

// write creates a file, or leaves nothing behind when it fails halfway.
func (w *workspace) write(name string, body []byte, mode fs.FileMode) error {
	err := w.root.WriteFile(name, body, mode)
	if err == nil {
		err = w.root.Chmod(name, mode)
	}
	if err != nil {
		_ = w.root.Remove(name)
	}
	return err
}

// makeParents creates the missing directories above name, outermost first, and
// returns the ones it created even when it fails halfway.
func (w *workspace) makeParents(name string) ([]string, error) {
	var missing, created []string
	for dir := path.Dir(name); dir != "."; dir = path.Dir(dir) {
		if _, err := w.root.Stat(dir); err == nil {
			break
		}
		missing = append(missing, dir)
	}
	for _, dir := range slices.Backward(missing) {
		if err := w.root.Mkdir(dir, 0o755); err != nil {
			return created, err
		}
		created = append(created, dir)
	}
	return created, nil
}

func (w *workspace) removeDirs(created []string) error {
	for _, dir := range slices.Backward(created) {
		if err := w.root.Remove(dir); err != nil {
			return err
		}
	}
	return nil
}

// pruneEmptied removes the directories a move or delete left empty, as version
// control would. Remove refuses a directory that still holds something.
func (w *workspace) pruneEmptied(plan []change) {
	for _, c := range plan {
		for dir := path.Dir(c.From); dir != "."; dir = path.Dir(dir) {
			if w.root.Remove(dir) != nil {
				break
			}
		}
	}
}
