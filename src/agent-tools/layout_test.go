package main

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
)

const manifest = `# How this repository is laid out.
apiVersion: openfactory/v1
apps:
  # The service.
  api:
    path: src/api
    tests:
      - src/api/tests/** # unit tests
  web:
    path: src/web
    tests:
      - "src/web/**/*.test.{ts,tsx}"
`

// layoutFixture returns the tool on a workspace, and the manifest it holds now.
func layoutFixture(t *testing.T, manifest string) (func(string) (string, error), func() string) {
	t.Helper()
	ws, state := fixture(t, "", "",
		"src/api/main.py", "src/api/credit_check.py", "src/api/tests/test_main.py", "src/api/tests/conftest.py",
		"src/web/app.ts", "src/web/app.test.ts", ".openfactory/run/README.md", manifestName)
	if err := ws.root.WriteFile(manifestName, []byte(manifest), 0o644); err != nil {
		t.Fatal(err)
	}
	set := func(arguments string) (string, error) { return layoutTool(ws.root).call(json.RawMessage(arguments)) }
	return set, func() string { return state()[manifestName] }
}

func TestLayoutChanges(t *testing.T) {
	for name, tc := range map[string]struct{ arguments, old, new, says string }{
		"tighter globs that still cover every test": {
			`{"app":"api","tests":["src/api/tests/*.py"]}`,
			"src/api/tests/** # unit tests", "src/api/tests/*.py", "No existing file changed sides",
		},
		"another place for future tests keeps the comment of the old one": {
			`{"app":"api","tests":["src/api/tests/**","e2e/api/**"]}`,
			"# unit tests\n", "# unit tests\n      - e2e/api/**\n", "e2e/api/**",
		},
		"the factory's own files are no source": {
			`{"app":"api","path":"src/api","tests":["src/api/tests/**",".openfactory/run/*.md"]}`,
			"# unit tests\n", "# unit tests\n      - .openfactory/run/*.md\n", "No existing file changed sides",
		},
		"a new app": {
			`{"app":"billing","path":"src/billing","tests":["src/billing/**/*_test.go"]}`,
			".{ts,tsx}\"\n", ".{ts,tsx}\"\n  billing:\n    path: src/billing\n    tests:\n      - src/billing/**/*_test.go\n",
			"src/billing does not exist yet",
		},
	} {
		t.Run(name, func(t *testing.T) {
			set, now := layoutFixture(t, manifest)
			said, err := set(tc.arguments)
			if err != nil || !strings.Contains(said, tc.says) {
				t.Fatalf("got %q, %v; want %q", said, err, tc.says)
			}
			if want := strings.Replace(manifest, tc.old, tc.new, 1); now() != want {
				t.Errorf("manifest:\n%s\nwant:\n%s", now(), want)
			}
		})
	}
}

func TestRefusedLayoutChangesSayWhyAndWriteNothing(t *testing.T) {
	for name, tc := range map[string]struct{ arguments, says string }{
		"source becomes a test":   {`{"app":"api","tests":["src/api/tests/**","src/api/*_check.py"]}`, "source files match the new test globs: src/api/credit_check.py. Use narrower"},
		"a test becomes source":   {`{"app":"api","tests":["src/api/tests/test_*.py"]}`, "match no test glob any more: src/api/tests/conftest.py. Add a glob"},
		"no source is left":       {`{"app":"new","path":"src/new","tests":["src/new/**"]}`, "leave no source"},
		"another app's directory": {`{"app":"api","tests":["src/api/tests/**","src/web/api/**"]}`, "the path of app web"},
		"another app's test glob": {`{"app":"new","path":"src/new","tests":["**/*.test.ts"]}`, "the path of app api"},
		"an unknown app":          {`{"app":"nope","tests":["a/**"]}`, "known: api, web"},
		"a moved app":             {`{"app":"api","path":"src/other","tests":["src/api/tests/**"]}`, "cannot be changed"},
		"a nested app":            {`{"app":"new","path":"src/api/new","tests":["src/api/new/tests/**"]}`, "overlaps src/api"},
		"an app outside src":      {`{"app":"new","path":"lib/new","tests":["lib/new/tests/**"]}`, "below src/"},
		"a glob that escapes":     {`{"app":"api","tests":["src/api/tests/**","{a,..}/x"]}`, "relative to the workspace"},
		"an absolute glob":        {`{"app":"api","tests":["src/api/tests/**","/x/**"]}`, "relative to the workspace"},
		"an open brace":           {`{"app":"api","tests":["src/api/tests/**","x.{a"]}`, "unterminated"},
		"a stray brace":           {`{"app":"api","tests":["src/api/tests/**","x.a}"]}`, "without a '{'"},
		"an empty brace":          {`{"app":"api","tests":["src/api/tests/**","x{}"]}`, "empty alternation"},
		"unreadable arguments":    {`{"app":1}`, "invalid arguments"},
	} {
		t.Run(name, func(t *testing.T) {
			set, now := layoutFixture(t, manifest)
			if said, err := set(tc.arguments); err == nil || !strings.Contains(err.Error(), tc.says) {
				t.Errorf("got %q, %v; want %q", said, err, tc.says)
			}
			if now() != manifest {
				t.Error("a refused change must write nothing")
			}
		})
	}
}

func TestTwoAppsNeverShareATest(t *testing.T) {
	set, _ := layoutFixture(t, strings.Replace(manifest, "- src/api/tests/** # unit tests", "- src/api/tests/**\n      - e2e/**", 1))
	if _, err := set(`{"app":"web","tests":["src/web/**/*.test.{ts,tsx}","e2e/web/**"]}`); err == nil || !strings.Contains(err.Error(), `"e2e/**", a test glob of app api`) {
		t.Fatalf("got %v", err)
	}
}

func TestLayoutNeedsAUsableManifest(t *testing.T) {
	for body, says := range map[string]string{
		"":                  "declares no apps",
		"theirs: true\n":    "declares no apps",
		"<<<<<<< a\nb: [\n": "not valid YAML",
	} {
		set, _ := layoutFixture(t, body)
		if _, err := set(`{"app":"a","path":"src/a","tests":["src/a/tests/**"]}`); err == nil || !strings.Contains(err.Error(), says) {
			t.Errorf("%q: got %v, want %q", body, err, says)
		}
	}
	set, now := layoutFixture(t, "apps: {}\n")
	if _, err := set(`{"app":"a","path":"src/a","tests":["**/*_test.go"]}`); err != nil {
		t.Fatal(err)
	}
	if want := "apps:\n  a:\n    path: src/a\n    tests:\n      - '**/*_test.go'\n"; now() != want {
		t.Errorf("manifest = %q, want %q", now(), want)
	}
}

// The backend's test_layout.py runs the same table.
func TestGlobsMeanWhatTheBackendReads(t *testing.T) {
	body, err := os.ReadFile("testdata/globs.json")
	if err != nil {
		t.Fatal(err)
	}
	var table map[string][][3]any
	if err := json.Unmarshal(body, &table); err != nil {
		t.Fatal(err)
	}
	split := func(glob string) []string { return strings.Split(glob, "/") }
	for kind, check := range map[string]func(one, two string) bool{
		"matches":  segmentMatches,
		"overlaps": func(one, two string) bool { return overlap(split(one), split(two)) && overlap(split(two), split(one)) },
		"reaches":  reachesUnder,
	} {
		if len(table[kind]) == 0 {
			t.Errorf("no cases for %s", kind)
		}
		for _, row := range table[kind] {
			if got := check(row[0].(string), row[1].(string)); got != row[2] {
				t.Errorf("%s(%q, %q) = %v", kind, row[0], row[1], got)
			}
		}
	}
}
