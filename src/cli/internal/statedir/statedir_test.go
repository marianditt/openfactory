package statedir

import (
	"os"
	"path/filepath"
	"testing"
)

// fakeCheckout writes the checkout markers into dir.
func fakeCheckout(t *testing.T, dir string) string {
	t.Helper()
	if err := os.MkdirAll(filepath.Join(dir, "src", "backend"), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "compose.yaml"), nil, 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "src", "backend", "pyproject.toml"), nil, 0o644); err != nil {
		t.Fatal(err)
	}
	return dir
}

func TestIsCheckout(t *testing.T) {
	root := fakeCheckout(t, t.TempDir())
	if !IsCheckout(root) {
		t.Fatalf("%s should look like a checkout", root)
	}
	if IsCheckout(filepath.Join(root, "src", "backend")) {
		t.Fatal("a bare src/backend/ directory is not a checkout")
	}
	if IsCheckout(t.TempDir()) {
		t.Fatal("an empty directory is not a checkout")
	}
}

func TestFindCheckoutWalksUp(t *testing.T) {
	root := fakeCheckout(t, t.TempDir())
	nested := filepath.Join(root, "src", "frontend")
	if err := os.MkdirAll(nested, 0o755); err != nil {
		t.Fatal(err)
	}
	if got := FindCheckout(nested); got != root {
		t.Fatalf("FindCheckout(%s) = %q, want %q", nested, got, root)
	}
	if got := FindCheckout(t.TempDir()); got != "" {
		t.Fatalf("FindCheckout outside a checkout = %q, want empty", got)
	}
}

func TestResolveExplicitWins(t *testing.T) {
	t.Setenv("OPENFACTORY_STATE_DIR", t.TempDir())
	got, err := Resolve(t.TempDir(), false)
	if err != nil {
		t.Fatal(err)
	}
	if !filepath.IsAbs(got.Dir) {
		t.Fatalf("explicit state dir should resolve absolute, got %q", got.Dir)
	}
}

func TestResolveEnvVar(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("OPENFACTORY_STATE_DIR", dir)
	got, err := Resolve("", false)
	if err != nil {
		t.Fatal(err)
	}
	if got.Dir != dir {
		t.Fatalf("env state dir = %q, want %q", got.Dir, dir)
	}
}

func TestResolveDevModeInsideCheckout(t *testing.T) {
	root := fakeCheckout(t, t.TempDir())
	t.Chdir(root)
	got, err := Resolve("", false)
	if err != nil {
		t.Fatal(err)
	}
	if !got.Dev || got.Checkout != root {
		t.Fatalf("inside a checkout: %+v", got)
	}
	if want := filepath.Join(root, StateDirName); got.Dir != want {
		t.Fatalf("dev state dir = %q, want %q", got.Dir, want)
	}
}

func TestResolveProdDefaultIsXDG(t *testing.T) {
	base := t.TempDir()
	t.Setenv("XDG_DATA_HOME", base)
	t.Setenv("HOME", t.TempDir()) // isolate legacy-state detection
	t.Setenv("OPENFACTORY_STATE_DIR", "")
	t.Chdir(t.TempDir()) // outside any checkout
	got, err := Resolve("", false)
	if err != nil {
		t.Fatal(err)
	}
	if got.Dev {
		t.Fatal("outside a checkout the state must not be dev mode")
	}
	if want := filepath.Join(base, "openfactory"); got.Dir != want {
		t.Fatalf("prod state dir = %q, want %q", got.Dir, want)
	}
}

func TestResolveAdoptsLegacyState(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_DATA_HOME", filepath.Join(home, "xdg")) // fresh, uninitialized
	t.Setenv("OPENFACTORY_STATE_DIR", "")
	t.Chdir(t.TempDir())
	legacy := filepath.Join(home, StateDirName)
	if err := os.MkdirAll(legacy, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(legacy, ManifestName), nil, 0o644); err != nil {
		t.Fatal(err)
	}
	got, err := Resolve("", false)
	if err != nil {
		t.Fatal(err)
	}
	if got.Dir != legacy {
		t.Fatalf("legacy state dir = %q, want %q", got.Dir, legacy)
	}
}

func TestResolveForceDevOutsideCheckoutFails(t *testing.T) {
	t.Setenv("OPENFACTORY_STATE_DIR", "")
	t.Chdir(t.TempDir())
	if _, err := Resolve("", true); err != ErrNoCheckout {
		t.Fatalf("forced dev outside a checkout: err = %v, want ErrNoCheckout", err)
	}
}
