package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io/fs"
	"maps"
	"os"
	"path"
	"regexp"
	"slices"
	"strings"

	"go.yaml.in/yaml/v3"
)

// The backend reads the same registry, with the same rules: see
// src/backend/openfactory/layout.py. testdata/globs.json holds both to one
// understanding of a glob.
const (
	manifestName = "openfactory.yaml"
	sourceRoot   = "src/"
	factoryDir   = ".openfactory/"
	maxListed    = 5
)

const layoutName = "set_test_globs"

const layoutDescription = "Set which files are the tests of one app in openfactory.yaml. " +
	"The globs replace the app's whole list, so include the ones to keep. " +
	"Every other file is source: tests and source can never overlap. " +
	"To register a new app, also give its path. " +
	"The change is refused, and nothing is written, when an existing file would turn from source into a test " +
	"or from a test into source, or when the globs reach into another app."

var layoutSchema = json.RawMessage(`{
  "type": "object",
  "additionalProperties": false,
  "required": ["app", "tests"],
  "properties": {
    "app": {"type": "string", "minLength": 1, "description": "The app's name in openfactory.yaml."},
    "path": {"type": "string", "minLength": 1, "description": "Only for a new app: its source directory, such as src/billing."},
    "tests": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1},
      "description": "Every test glob of the app, relative to the workspace: ** crosses directories, {a,b} alternates."}
  }
}`)

type app struct {
	Path  string   `yaml:"path"`
	Tests []string `yaml:"tests"`
}

type layoutChange struct {
	App   string   `json:"app"`
	Path  string   `json:"path"`
	Tests []string `json:"tests"`
}

func layoutTool(root *os.Root) tool {
	return tool{layoutName, layoutDescription, layoutSchema, func(arguments json.RawMessage) (string, error) {
		var change layoutChange
		if err := json.Unmarshal(arguments, &change); err != nil {
			return "", fmt.Errorf("invalid arguments: %w", err)
		}
		text, err := setTestGlobs(root, change)
		if err != nil {
			return "", fmt.Errorf("nothing was changed: %w", err)
		}
		return text, nil
	}}
}

// setTestGlobs checks the change against the other apps and every existing
// file, then writes it.
func setTestGlobs(root *os.Root, change layoutChange) (string, error) {
	document, registry, err := readManifest(root)
	if err != nil {
		return "", err
	}
	var before map[string]app
	if err := registry.Decode(&before); err != nil {
		return "", fmt.Errorf("the apps in %s cannot be read: %w", manifestName, err)
	}
	next, err := changedApp(before, change)
	if err != nil {
		return "", err
	}
	if err := checkGlobs(before, change.App, next); err != nil {
		return "", err
	}
	after := maps.Clone(before)
	if after == nil {
		after = map[string]app{}
	}
	after[change.App] = next
	if err := checkFiles(root, before, after); err != nil {
		return "", err
	}
	writeApp(registry, change.App, next)
	var body bytes.Buffer
	encoder := yaml.NewEncoder(&body)
	encoder.SetIndent(2)
	if err := encoder.Encode(document); err != nil {
		return "", err
	}
	if err := root.WriteFile(manifestName, body.Bytes(), 0o644); err != nil {
		return "", err
	}
	text := fmt.Sprintf("%s is updated. The tests of %s are now %s; everything else in %s is source. No existing file changed sides.",
		manifestName, change.App, strings.Join(next.Tests, ", "), next.Path)
	if _, err := root.Stat(next.Path); errors.Is(err, fs.ErrNotExist) {
		text += fmt.Sprintf(" %s does not exist yet: the implementer has to create it in this run.", next.Path)
	}
	return text, nil
}

// readManifest returns the manifest and the apps mapping inside it. Working on
// the parsed document keeps the comments and everything the tool does not change.
func readManifest(root *os.Root) (document, registry *yaml.Node, err error) {
	body, err := root.ReadFile(manifestName)
	if errors.Is(err, fs.ErrNotExist) {
		return nil, nil, fmt.Errorf("the repository has no %s; ask the human to add one", manifestName)
	}
	if err != nil {
		return nil, nil, err
	}
	document = &yaml.Node{}
	if err := yaml.Unmarshal(body, document); err != nil {
		return nil, nil, fmt.Errorf("%s is not valid YAML: %w", manifestName, err)
	}
	if len(document.Content) == 1 {
		registry = valueOf(document.Content[0], "apps")
	}
	if registry == nil || registry.Kind != yaml.MappingNode {
		return nil, nil, fmt.Errorf("%s declares no apps; ask the human to add them", manifestName)
	}
	return document, registry, nil
}

// valueOf returns the value a mapping holds for key, or nil.
func valueOf(mapping *yaml.Node, key string) *yaml.Node {
	for i := 0; i+1 < len(mapping.Content); i += 2 {
		if mapping.Content[i].Value == key {
			return mapping.Content[i+1]
		}
	}
	return nil
}

// changedApp is the entry the change asks for: a known app's, or a new one's.
func changedApp(apps map[string]app, change layoutChange) (app, error) {
	next := app{Path: change.Path, Tests: change.Tests}
	known, ok := apps[change.App]
	if !ok {
		return next, checkNewApp(apps, change)
	}
	if change.Path != "" && change.Path != known.Path {
		return app{}, fmt.Errorf("%s is the app at %s, and an app's path cannot be changed; leave path out", change.App, known.Path)
	}
	next.Path = known.Path
	return next, nil
}

func checkNewApp(apps map[string]app, change layoutChange) error {
	if change.Path == "" {
		names := strings.Join(slices.Sorted(maps.Keys(apps)), ", ")
		return fmt.Errorf("there is no app %q (known: %s); to register it, give its path", change.App, names)
	}
	if strings.TrimSpace(change.App) != change.App || change.App == "" {
		return fmt.Errorf("%q is not a usable app name", change.App)
	}
	if path.Clean(change.Path) != change.Path || !strings.HasPrefix(change.Path, sourceRoot) || strings.ContainsAny(change.Path, wildcards) {
		return fmt.Errorf("the path %q must be a plain directory below %s, such as %s%s", change.Path, sourceRoot, sourceRoot, change.App)
	}
	for name, other := range apps {
		if strings.HasPrefix(change.Path+"/", other.Path+"/") || strings.HasPrefix(other.Path+"/", change.Path+"/") {
			return fmt.Errorf("%s overlaps %s, the path of app %s; use a directory of its own", change.Path, other.Path, name)
		}
	}
	return nil
}

// checkGlobs refuses globs that are malformed, leave the app no source, or can
// match a file of another app, whether or not such a file exists yet.
func checkGlobs(apps map[string]app, name string, next app) error {
	for _, glob := range next.Tests {
		variants, err := checkGlob(glob, next)
		if err != nil {
			return err
		}
		for _, otherName := range slices.Sorted(maps.Keys(apps)) {
			if otherName == name {
				continue
			}
			if err := checkAgainst(glob, variants, next, otherName, apps[otherName]); err != nil {
				return err
			}
		}
	}
	return nil
}

// checkGlob judges one glob by itself and returns its brace-free variants.
func checkGlob(glob string, next app) ([]string, error) {
	variants, err := expandBraces(glob)
	if err != nil {
		return nil, err
	}
	if strings.TrimSpace(glob) != glob || !allPlain(variants) {
		return nil, fmt.Errorf("the glob %q must name files by a plain path relative to the workspace, such as %s/tests/**", glob, next.Path)
	}
	matcher, err := compileGlob(glob)
	if err != nil {
		return nil, err
	}
	if matcher.MatchString(next.Path+"/any") && matcher.MatchString(next.Path+"/any/any") {
		return nil, fmt.Errorf("the glob %q would make every file of %s a test and leave no source; use a narrower one, such as %s/tests/**", glob, next.Path, next.Path)
	}
	return variants, nil
}

func allPlain(variants []string) bool {
	return !slices.ContainsFunc(variants, func(v string) bool {
		return path.Clean(v) != v || path.IsAbs(v) || v == "." || strings.HasPrefix(v+"/", "../")
	})
}

func checkAgainst(glob string, variants []string, next app, otherName string, other app) error {
	for _, variant := range variants {
		if reachesUnder(variant, other.Path) {
			return fmt.Errorf("the glob %q can match files in %s, the path of app %s; start it with this app's path, such as %s/", glob, other.Path, otherName, next.Path)
		}
	}
	for _, otherGlob := range other.Tests {
		otherVariants, err := expandBraces(otherGlob)
		if err != nil {
			return err
		}
		for _, theirs := range otherVariants {
			if reachesUnder(theirs, next.Path) {
				return fmt.Errorf("the test glob %q of app %s can match files in %s; make that one narrower first", otherGlob, otherName, next.Path)
			}
			for _, ours := range variants {
				if overlap(strings.Split(ours, "/"), strings.Split(theirs, "/")) {
					return fmt.Errorf("the glob %q can match the same files as %q, a test glob of app %s; every test belongs to one app, so use a narrower glob", glob, otherGlob, otherName)
				}
			}
		}
	}
	return nil
}

// checkFiles refuses a change that moves an existing file to the other side:
// the tester would see source, or the implementer a test.
func checkFiles(root *os.Root, before, after map[string]app) error {
	was, err := testFiles(root, before)
	if err != nil {
		return err
	}
	is, err := testFiles(root, after)
	if err != nil {
		return err
	}
	var problems []string
	if toTest := without(is, was); len(toTest) > 0 {
		problems = append(problems, "these source files match the new test globs: "+listed(toTest)+
			". Use narrower globs, or have the implementer move or delete the files first")
	}
	if toSource := without(was, is); len(toSource) > 0 {
		problems = append(problems, "these tests match no test glob any more: "+listed(toSource)+
			". Add a glob that covers them, or have the tester move or delete the files first")
	}
	if len(problems) > 0 {
		return errors.New(strings.Join(problems, "; and "))
	}
	return nil
}

// testFiles lists the existing files that any app's globs make a test.
func testFiles(root *os.Root, apps map[string]app) ([]string, error) {
	var matchers []*regexp.Regexp
	for _, entry := range apps {
		for _, glob := range entry.Tests {
			matcher, err := compileGlob(glob)
			if err != nil {
				return nil, err
			}
			matchers = append(matchers, matcher)
		}
	}
	files, err := regularFiles(root)
	return slices.DeleteFunc(files, func(name string) bool {
		return name == manifestName || strings.HasPrefix(name, factoryDir) ||
			!slices.ContainsFunc(matchers, func(m *regexp.Regexp) bool { return m.MatchString(name) })
	}), err
}

func without(names, others []string) []string {
	return slices.DeleteFunc(slices.Clone(names), func(name string) bool { return slices.Contains(others, name) })
}

func listed(names []string) string {
	if len(names) <= maxListed {
		return strings.Join(names, ", ")
	}
	return fmt.Sprintf("%s, and %d more", strings.Join(names[:maxListed], ", "), len(names)-maxListed)
}

// writeApp puts the entry into the registry. A glob that stays keeps its node,
// and with it its comment and quotes.
func writeApp(registry *yaml.Node, name string, next app) {
	entry := valueOf(registry, name)
	if entry == nil {
		entry = &yaml.Node{Kind: yaml.MappingNode}
		entry.Content = []*yaml.Node{scalar("path"), scalar(next.Path)}
		registry.Content = append(registry.Content, scalar(name), entry)
		registry.Style = 0 // an empty registry may be written as {}
	}
	tests := valueOf(entry, "tests")
	if tests == nil {
		tests = &yaml.Node{}
		entry.Content = append(entry.Content, scalar("tests"), tests)
	}
	if tests.Kind != yaml.SequenceNode {
		*tests = yaml.Node{Kind: yaml.SequenceNode}
	}
	known := map[string]*yaml.Node{}
	for _, item := range tests.Content {
		known[item.Value] = item
	}
	tests.Content = nil
	for _, glob := range next.Tests {
		item := known[glob]
		if item == nil {
			item = scalar(glob)
		}
		tests.Content = append(tests.Content, item)
	}
}

func scalar(value string) *yaml.Node {
	node := &yaml.Node{}
	node.SetString(value)
	return node
}
