package main

import (
	"bytes"
	"encoding/json"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// fixture builds a workspace whose files hold their own name, and returns it
// with a function listing what it holds now.
func fixture(t *testing.T, allow, deny string, files ...string) (*workspace, func() map[string]string) {
	t.Helper()
	dir := t.TempDir()
	for _, name := range files {
		full := filepath.Join(dir, name)
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, []byte(name), 0o755); err != nil {
			t.Fatal(err)
		}
	}
	scopeFile := filepath.Join(t.TempDir(), "scope.json")
	if err := os.WriteFile(scopeFile, []byte(`{"allow":[`+allow+`],"deny":[`+deny+`]}`), 0o600); err != nil {
		t.Fatal(err)
	}
	rules, err := loadScope(scopeFile)
	if err != nil {
		t.Fatal(err)
	}
	root, err := os.OpenRoot(dir)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = root.Close() })
	return &workspace{root: root, scope: rules}, func() map[string]string {
		found := map[string]string{}
		if err := fs.WalkDir(root.FS(), ".", func(name string, entry fs.DirEntry, err error) error {
			if err != nil || name == "." {
				return err
			}
			if entry.IsDir() {
				found[name+"/"] = ""
				return nil
			}
			body, err := os.ReadFile(filepath.Join(dir, name))
			found[name] = string(body)
			return err
		}); err != nil {
			t.Fatal(err)
		}
		return found
	}
}

func filesOf(state map[string]string) []string {
	return slices.DeleteFunc(slices.Sorted(maps.Keys(state)), func(name string) bool { return strings.HasSuffix(name, "/") })
}

func TestBatches(t *testing.T) {
	files := []string{"src/a.ts", "src/deep/b.ts", "src/deep/c.md", "other/d.ts"}
	for name, tc := range map[string]struct {
		batch batch
		want  []string
	}{
		"glob move keeps the structure below its anchor": {
			batch{Operation: "move", Selectors: []string{"src/**/*.ts"}, Destination: "lib/"},
			[]string{"lib/a.ts", "lib/deep/b.ts", "other/d.ts", "src/deep/c.md"},
		},
		"copy into an existing directory": {
			batch{Operation: "copy", Selectors: []string{"src/a.ts"}, Destination: "other"},
			[]string{"other/a.ts", "other/d.ts", "src/a.ts", "src/deep/b.ts", "src/deep/c.md"},
		},
		"a directory selects everything below it": {
			batch{Operation: "move", Selectors: []string{"src/deep"}, Kind: "literal", Destination: "moved/"},
			[]string{"moved/deep/b.ts", "moved/deep/c.md", "other/d.ts", "src/a.ts"},
		},
		"a template renames": {
			batch{Operation: "move", Selectors: []string{`\.ts$`}, Kind: "regex", Destination: "{path}x"},
			[]string{"other/d.tsx", "src/a.tsx", "src/deep/b.tsx", "src/deep/c.md"},
		},
		"overlapping selectors and alternation": {
			batch{Operation: "delete", Selectors: []string{"**/*.{ts,md}", "src/a.ts"}},
			nil,
		},
		"a single file moves to a new name": {
			batch{Operation: "move", Selectors: []string{"./src/a.ts"}, Destination: "new/z.ts"},
			[]string{"new/z.ts", "other/d.ts", "src/deep/b.ts", "src/deep/c.md"},
		},
	} {
		t.Run(name, func(t *testing.T) {
			ws, state := fixture(t, `"**"`, "", files...)
			changes, err := ws.apply(tc.batch)
			if err != nil {
				t.Fatal(err)
			}
			after := state()
			if got := filesOf(after); !slices.Equal(got, tc.want) {
				t.Fatalf("files = %v, want %v", got, tc.want)
			}
			for _, c := range changes {
				if c.To != "" && after[c.To] != c.From {
					t.Errorf("%s holds %q, want the content of %s", c.To, after[c.To], c.From)
				}
			}
		})
	}
}

func TestCopyKeepsTheFileMode(t *testing.T) {
	ws, _ := fixture(t, `"**"`, "", "run.sh")
	if _, err := ws.apply(batch{Operation: "copy", Selectors: []string{"run.sh"}, Destination: "b.sh"}); err != nil {
		t.Fatal(err)
	}
	info, err := ws.root.Stat("b.sh")
	if err != nil || info.Mode().Perm() != 0o755 {
		t.Fatalf("mode = %v, %v", info, err)
	}
}

func TestRefusedBatchesChangeNothing(t *testing.T) {
	files := []string{"src/a.ts", "src/b.ts", "tests/hidden.ts", "kept/a.ts", "file"}
	move := func(destination string, selectors ...string) batch {
		return batch{Operation: "move", Selectors: selectors, Destination: destination}
	}
	for name, tc := range map[string]struct {
		batch batch
		want  string
	}{
		"a denied source":             {batch{Operation: "delete", Selectors: []string{"**"}}, "outside the paths"},
		"a denied destination":        {move("tests/", "src/*"), "outside the paths"},
		"a collision":                 {move("kept/", "src/*"), "kept/a.ts already exists"},
		"two files on one path":       {move("new.ts", "src/*"), "two files map to new.ts"},
		"no match":                    {move("x/", "nope/*"), "no file matches"},
		"an escaping destination":     {move("../out/", "src/*"), "inside the workspace"},
		"an absolute destination":     {move("/tmp/", "src/*"), "inside the workspace"},
		"an escaping selector":        {move("x/", "../*"), "no file matches"},
		"a file as parent":            {move("file/x", "src/a.ts"), "not a directory"},
		"a missing destination":       {batch{Operation: "copy", Selectors: []string{"src/*"}}, "need a destination"},
		"an unknown operation":        {batch{Operation: "chmod", Selectors: []string{"src/*"}}, "unknown operation"},
		"no selector":                 {batch{Operation: "delete"}, "at least one selector"},
		"an unterminated class":       {move("x/", "src/[ab"), "unterminated character class"},
		"an unterminated alternation": {move("x/", "src/{a,b"), "unterminated alternation"},
	} {
		t.Run(name, func(t *testing.T) {
			ws, state := fixture(t, `"**"`, `"tests/**"`, files...)
			before := state()
			_, err := ws.apply(tc.batch)
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("error = %v, want %q", err, tc.want)
			}
			if strings.Contains(err.Error(), "hidden") {
				t.Errorf("the refusal names a hidden path: %v", err)
			}
			if after := state(); !maps.Equal(before, after) {
				t.Errorf("workspace changed: %v", after)
			}
		})
	}
}

func TestAFailureHalfwayIsUndone(t *testing.T) {
	// The first file lands on "n", which the second one needs as a directory.
	for _, operation := range []string{"move", "copy"} {
		ws, state := fixture(t, `"**"`, "", "one/n", "two/n/y", "zero/new/z")
		before := state()
		_, err := ws.apply(batch{Operation: operation, Selectors: []string{"zero/**", "one/*", "two/**"}, Destination: "{suffix}"})
		if err == nil || !strings.Contains(err.Error(), "nothing was changed") || strings.Contains(err.Error(), "undoing") {
			t.Fatalf("%s: error = %v", operation, err)
		}
		if after := state(); !maps.Equal(before, after) {
			t.Errorf("%s left %v", operation, after)
		}
	}
}

func TestAnEmptyScopeAllowsNothing(t *testing.T) {
	ws, _ := fixture(t, "", "", "a")
	if _, err := ws.apply(batch{Operation: "delete", Selectors: []string{"a"}}); err == nil {
		t.Fatal("an empty scope must refuse everything")
	}
}

func TestSymlinksAreNeverFollowed(t *testing.T) {
	ws, _ := fixture(t, `"**"`, "", "a", "dir/b")
	outside := t.TempDir()
	if err := os.WriteFile(filepath.Join(outside, "secret"), []byte("s"), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, target := range map[string]string{"out": outside, "secret": filepath.Join(outside, "secret")} {
		if err := os.Symlink(target, filepath.Join(ws.root.Name(), name)); err != nil {
			t.Fatal(err)
		}
	}
	for _, b := range []batch{
		{Operation: "copy", Selectors: []string{"secret"}, Destination: "c"},
		{Operation: "copy", Selectors: []string{"out/secret"}, Destination: "c"},
		{Operation: "move", Selectors: []string{"a"}, Destination: "out/a"},
	} {
		if _, err := ws.apply(b); err == nil {
			t.Errorf("%v must be refused", b)
		}
	}
	if entries, err := os.ReadDir(outside); err != nil || len(entries) != 1 {
		t.Fatalf("outside directory changed: %v %v", entries, err)
	}
}

func TestProtocol(t *testing.T) {
	ws, state := fixture(t, `"**"`, "", "a")
	in := strings.Join([]string{
		`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}`,
		`{"jsonrpc":"2.0","method":"notifications/initialized"}`,
		`{"jsonrpc":"2.0","id":2,"method":"tools/list"}`,
		`{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"bulk_files","arguments":{"operation":"move","selectors":["a"],"destination":"b"}}}`,
		`{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"bulk_files","arguments":{"operation":"delete","selectors":["a"]}}}`,
		`{"jsonrpc":"2.0","id":"five","method":"nope"}`,
		`not json`,
		`{"jsonrpc":"2.0","id":6,"method":"ping"}`,
	}, "\n")
	var out bytes.Buffer
	if err := serve(bulkTool(ws), strings.NewReader(in), &out); err != nil {
		t.Fatal(err)
	}
	var replies []string
	decoder := json.NewDecoder(&out)
	for decoder.More() {
		var reply json.RawMessage
		if err := decoder.Decode(&reply); err != nil {
			t.Fatal(err)
		}
		replies = append(replies, string(reply))
	}
	for i, want := range []string{
		`"protocolVersion":"2025-06-18"`, `"name":"bulk_files"`, `"isError":false`, `"isError":true`,
		`"id":"five","error":{"code":-32601`, `"code":-32700`, `"id":6,"result":{}`,
	} {
		if len(replies) != 7 || !strings.Contains(replies[i], want) {
			t.Fatalf("reply %d of %d = %v, want %s", i, len(replies), replies, want)
		}
	}
	if got := filesOf(state()); !slices.Equal(got, []string{"b"}) {
		t.Errorf("files = %v", got)
	}
}

func TestItRefusesToStartWithoutAScope(t *testing.T) {
	if err := run([]string{bulkName, filepath.Join(t.TempDir(), "missing")}, strings.NewReader(""), &bytes.Buffer{}); err == nil {
		t.Fatal("a missing scope file must stop the tool")
	}
}
