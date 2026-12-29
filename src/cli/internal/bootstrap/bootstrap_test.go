package bootstrap

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/marianditt/openfactory/cli/internal/product"
	"github.com/marianditt/openfactory/cli/internal/statedir"
)

func TestEnsureTreeCreatesEveryMountPoint(t *testing.T) {
	state := filepath.Join(t.TempDir(), "openfactory")
	if err := EnsureTree(state); err != nil {
		t.Fatal(err)
	}
	for _, dir := range tree(state) {
		if info, err := os.Stat(dir); err != nil || !info.IsDir() {
			t.Fatalf("expected directory %s", dir)
		}
	}
}

// newState returns a release-mode state directory with its tree in place.
func newState(t *testing.T) statedir.Resolved {
	t.Helper()
	state := filepath.Join(t.TempDir(), "openfactory")
	if err := EnsureTree(state); err != nil {
		t.Fatal(err)
	}
	return statedir.Resolved{Dir: state}
}

func mustEnsureState(t *testing.T, resolved statedir.Resolved, version string) {
	t.Helper()
	if _, err := EnsureState(resolved, version); err != nil {
		t.Fatal(err)
	}
}

func readFile(t *testing.T, path string) string {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return string(raw)
}

func assertProdEnvWithoutImages(t *testing.T, env string) {
	t.Helper()
	if !strings.Contains(env, "OPENFACTORY_ENV=prod") {
		t.Fatal("prod env should be recorded in .env")
	}
	if strings.Contains(env, "_IMAGE=openfactory") || strings.Contains(env, "_IMAGE=ghcr.io") {
		t.Fatal("an image name in .env would outlive the next upgrade")
	}
}

func assertComposePinnedTo(t *testing.T, compose, version string) {
	t.Helper()
	if !strings.Contains(compose, product.BackendImage(version)) {
		t.Fatal("release compose should pin the backend image version")
	}
	if strings.Contains(compose, "__VERSION__") {
		t.Fatal("no placeholder may survive rendering")
	}
}

func TestEnsureStateSeedsDefaultsOnce(t *testing.T) {
	resolved := newState(t)

	first, err := EnsureState(resolved, "v9.9.9")
	if err != nil {
		t.Fatal(err)
	}
	if !first.CreatedManifest || !first.CreatedEnv {
		t.Fatalf("first seed should create everything: %+v", first)
	}

	assertProdEnvWithoutImages(t, readFile(t, resolved.EnvFile()))

	second, err := EnsureState(resolved, "v9.9.9")
	if err != nil {
		t.Fatal(err)
	}
	if second.CreatedManifest || second.CreatedEnv {
		t.Fatalf("second seed must not rewrite cockpit-owned files: %+v", second)
	}

	// The generated Compose file always follows the requested version.
	assertComposePinnedTo(t, readFile(t, resolved.ComposeFile()), "v9.9.9")
}

func TestEnsureStateDevRendersBuildBasedCompose(t *testing.T) {
	checkout := t.TempDir()
	if err := os.MkdirAll(filepath.Join(checkout, "src", "backend"), 0o755); err != nil {
		t.Fatal(err)
	}
	resolved := newState(t)
	resolved.Dev, resolved.Checkout = true, checkout

	mustEnsureState(t, resolved, "v9.9.9")
	compose := readFile(t, resolved.ComposeFile())
	if !strings.Contains(compose, "build: ${OPENFACTORY_BACKEND_CONTEXT:-./src/backend}") {
		t.Fatal("dev compose should build the backend from the checkout")
	}
	if !strings.Contains(compose, "build: ${OPENFACTORY_COCKPIT_CONTEXT:-./src/frontend}") {
		t.Fatal("dev compose should build the cockpit from the checkout")
	}
	if strings.Contains(compose, "__VERSION__") || strings.Contains(compose, "__BACKEND_SOURCE__") {
		t.Fatal("no placeholder may survive rendering")
	}

}

func TestEnsureTreeReportsUnwritableState(t *testing.T) {
	if os.Geteuid() == 0 {
		t.Skip("root writes everywhere; the permission probe cannot fail")
	}
	state := filepath.Join(t.TempDir(), "locked")
	if err := os.Mkdir(state, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(state, 0o555); err != nil {
		t.Fatal(err)
	}
	defer os.Chmod(state, 0o755)
	err := EnsureTree(filepath.Join(state, "data"))
	if err == nil {
		t.Fatal("a read-only parent must fail the tree check")
	}
	if _, ok := err.(*ErrStateUnwritable); !ok {
		t.Fatalf("expected ErrStateUnwritable, got %v", err)
	}
}

func TestEnsureStateRetiresOurImagesButKeepsTheOperators(t *testing.T) {
	resolved := newState(t)
	env := resolved.EnvFile()
	before := "OPENFACTORY_AGENT_IMAGE=ghcr.io/marianditt/openfactory-agent:v1.2.15\n" +
		"OPENFACTORY_CHECKS_IMAGE=registry.example/my-toolchain:7\n" +
		"OPENFACTORY_SANDBOX_IMAGE=openfactory-sandbox:dev\n" +
		"OPENFACTORY_SANDBOX_NETWORK=openfactory-sandbox\n" +
		"UNRELATED=kept\n"
	if err := os.WriteFile(env, []byte(before), 0o600); err != nil {
		t.Fatal(err)
	}
	mustEnsureState(t, resolved, "v4.0.0")
	raw := readFile(t, env)
	want := "OPENFACTORY_CHECKS_IMAGE=registry.example/my-toolchain:7\nUNRELATED=kept\n"
	if raw != want {
		t.Fatalf("got:\n%s\nwant:\n%s", raw, want)
	}
}

// An upgrade from the cockpit used to leave a stack file that belongs to
// root. Read-only files stand in for it: neither can be written into.
func TestEnsureStateReplacesAStackFileItCannotWriteTo(t *testing.T) {
	resolved := newState(t)
	for _, path := range []string{resolved.ComposeFile(), resolved.ComposeFile() + ".new"} {
		if err := os.WriteFile(path, []byte("old"), 0o444); err != nil {
			t.Fatal(err)
		}
	}
	mustEnsureState(t, resolved, "v9.9.9")
	raw := readFile(t, resolved.ComposeFile())
	if !strings.Contains(raw, "openfactory-backend:v9.9.9") {
		t.Fatalf("the stack file was not replaced:\n%s", raw)
	}
}
