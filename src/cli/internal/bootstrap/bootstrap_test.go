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

func TestEnsureStateSeedsDefaultsOnce(t *testing.T) {
	state := filepath.Join(t.TempDir(), "openfactory")
	if err := EnsureTree(state); err != nil {
		t.Fatal(err)
	}
	resolved := statedir.Resolved{Dir: state}

	first, err := EnsureState(resolved, "v9.9.9")
	if err != nil {
		t.Fatal(err)
	}
	if !first.CreatedManifest || !first.CreatedEnv {
		t.Fatalf("first seed should create everything: %+v", first)
	}

	raw, err := os.ReadFile(resolved.EnvFile())
	if err != nil {
		t.Fatal(err)
	}
	env := string(raw)
	if !strings.Contains(env, "OPENFACTORY_ENV=prod") {
		t.Fatal("prod env should be recorded in .env")
	}
	if strings.Contains(env, "_IMAGE=openfactory") || strings.Contains(env, "_IMAGE=ghcr.io") {
		t.Fatal("an image name in .env would outlive the next upgrade")
	}

	second, err := EnsureState(resolved, "v9.9.9")
	if err != nil {
		t.Fatal(err)
	}
	if second.CreatedManifest || second.CreatedEnv {
		t.Fatalf("second seed must not rewrite cockpit-owned files: %+v", second)
	}

	// The generated Compose file always follows the requested version.
	compose, err := os.ReadFile(resolved.ComposeFile())
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(compose), product.BackendImage("v9.9.9")) {
		t.Fatal("release compose should pin the backend image version")
	}
	if strings.Contains(string(compose), "__VERSION__") {
		t.Fatal("no placeholder may survive rendering")
	}
}

func TestEnsureStateDevRendersBuildBasedCompose(t *testing.T) {
	checkout := t.TempDir()
	if err := os.MkdirAll(filepath.Join(checkout, "src", "backend"), 0o755); err != nil {
		t.Fatal(err)
	}
	state := filepath.Join(t.TempDir(), "openfactory")
	if err := EnsureTree(state); err != nil {
		t.Fatal(err)
	}
	resolved := statedir.Resolved{Dir: state, Dev: true, Checkout: checkout}

	if _, err := EnsureState(resolved, "v9.9.9"); err != nil {
		t.Fatal(err)
	}
	compose, err := os.ReadFile(resolved.ComposeFile())
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(compose), "build: ${OPENFACTORY_BACKEND_CONTEXT:-./src/backend}") {
		t.Fatal("dev compose should build the backend from the checkout")
	}
	if !strings.Contains(string(compose), "build: ${OPENFACTORY_COCKPIT_CONTEXT:-./src/frontend}") {
		t.Fatal("dev compose should build the cockpit from the checkout")
	}
	if strings.Contains(string(compose), "__VERSION__") || strings.Contains(string(compose), "__BACKEND_SOURCE__") {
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
	state := filepath.Join(t.TempDir(), "openfactory")
	if err := EnsureTree(state); err != nil {
		t.Fatal(err)
	}
	resolved := statedir.Resolved{Dir: state}
	env := resolved.EnvFile()
	before := "OPENFACTORY_AGENT_IMAGE=ghcr.io/marianditt/openfactory-agent:v1.2.15\n" +
		"OPENFACTORY_CHECKS_IMAGE=registry.example/my-toolchain:7\n" +
		"OPENFACTORY_SANDBOX_IMAGE=openfactory-sandbox:dev\n" +
		"OPENFACTORY_SANDBOX_NETWORK=openfactory-sandbox\n" +
		"UNRELATED=kept\n"
	if err := os.WriteFile(env, []byte(before), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := EnsureState(resolved, "v4.0.0"); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(env)
	if err != nil {
		t.Fatal(err)
	}
	want := "OPENFACTORY_CHECKS_IMAGE=registry.example/my-toolchain:7\nUNRELATED=kept\n"
	if string(raw) != want {
		t.Fatalf("got:\n%s\nwant:\n%s", raw, want)
	}
}

// An upgrade from the cockpit used to leave a stack file that belongs to
// root. Read-only files stand in for it: neither can be written into.
func TestEnsureStateReplacesAStackFileItCannotWriteTo(t *testing.T) {
	state := filepath.Join(t.TempDir(), "openfactory")
	if err := EnsureTree(state); err != nil {
		t.Fatal(err)
	}
	resolved := statedir.Resolved{Dir: state}
	for _, path := range []string{resolved.ComposeFile(), resolved.ComposeFile() + ".new"} {
		if err := os.WriteFile(path, []byte("old"), 0o444); err != nil {
			t.Fatal(err)
		}
	}
	if _, err := EnsureState(resolved, "v9.9.9"); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(resolved.ComposeFile())
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(string(raw), "openfactory-backend:v9.9.9") {
		t.Fatalf("the stack file was not replaced:\n%s", raw)
	}
}
