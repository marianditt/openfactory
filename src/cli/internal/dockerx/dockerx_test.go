package dockerx

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestImageRefsFromCompose(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "compose.yaml")
	content := "" +
		"services:\n" +
		"  helper:\n" +
		"    image: postgres:16-alpine\n" +
		"  backend:\n" +
		"    image: \"ghcr.io/marianditt/openfactory-backend:v1.2.3\"\n" +
		"  cockpit:\n" +
		"    build: ./src/frontend\n" +
		"networks:\n" +
		"  default: {}\n"
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
	refs := ImageRefsFromCompose(path)
	if len(refs) != 2 {
		t.Fatalf("expected 2 refs, got %v", refs)
	}
	if refs[0] != "postgres:16-alpine" {
		t.Fatalf("refs[0] = %q", refs[0])
	}
	if refs[1] != "ghcr.io/marianditt/openfactory-backend:v1.2.3" {
		t.Fatalf("quoted refs should be unquoted, refs[1] = %q", refs[1])
	}
}

func TestImageRefsFromComposeMissingFile(t *testing.T) {
	if refs := ImageRefsFromCompose(filepath.Join(t.TempDir(), "nope.yaml")); refs != nil {
		t.Fatalf("missing file should yield no refs, got %v", refs)
	}
}

// TestRemoveTreeRemovesRootOwnedLeftovers proves the no-sudo guarantee on the
// exact failure mode it exists for: Docker created bind-mount hosts as root,
// so the invoking user cannot delete them. The root-owned fixture is created
// through Docker itself — the only way a non-root test can produce it.
func TestRemoveTreeRemovesRootOwnedLeftovers(t *testing.T) {
	if _, err := exec.LookPath("docker"); err != nil {
		t.Skip("docker is not available")
	}
	if err := Available(); err != nil {
		t.Skipf("docker daemon is unreachable: %v", err)
	}
	if os.Geteuid() == 0 {
		t.Skip("running as root; ownership cannot differ")
	}

	dir := t.TempDir()
	script := "mkdir -p /wipe/root/tree && echo x > /wipe/root/tree/file && chown -R 0:0 /wipe/root"
	if _, err := Run("run", "--rm", "-v", dir+":/wipe", wipeImage, "sh", "-c", script); err != nil {
		t.Fatalf("could not create the root-owned fixture: %v", err)
	}

	// Sanity: the fixture really is undeletable by this user, and the
	// directory exists before the removal.
	owned := filepath.Join(dir, "root", "tree", "file")
	if _, err := os.Stat(owned); err != nil {
		// The container ran but the fixture is not here: the daemon
		// resolved the bind mount against a filesystem of its own.
		// That is docker-outside-of-docker — a remote daemon, or the
		// host's socket mounted into a container, as CI sandboxes
		// often provide Docker — and this test's premise (the
		// root-owned tree is visible to this process) is void there.
		t.Skipf("the Docker daemon does not share this filesystem: %v", err)
	}
	if os.RemoveAll(dir) == nil {
		t.Fatal("a root-owned tree should not be deletable by the invoking user")
	}

	if err := RemoveTree(dir); err != nil {
		t.Fatalf("RemoveTree must remove root-owned leftovers without sudo: %v", err)
	}
	if _, err := os.Stat(dir); !os.IsNotExist(err) {
		t.Fatal("the state directory should be gone")
	}
}

// TestEnsureManagedNetworkCreatesAndIsIdempotent proves the up-command's
// contract for the gate network: Compose never creates it (no service
// references it), so the CLI must — exactly once, and labeled for the
// reset sweeps.
func TestEnsureManagedNetworkCreatesAndIsIdempotent(t *testing.T) {
	if _, err := exec.LookPath("docker"); err != nil {
		t.Skip("docker is not available")
	}
	if err := Available(); err != nil {
		t.Skipf("docker daemon is unreachable: %v", err)
	}

	name := "openfactory-test-gate-network"
	t.Cleanup(func() { _ = RemoveNetwork(name) })
	_ = RemoveNetwork(name) // a leftover from an interrupted earlier run

	created, err := EnsureManagedNetwork(name)
	if err != nil || !created {
		t.Fatalf("first ensure should create the network: created=%v err=%v", created, err)
	}
	if !NetworkExists(name) {
		t.Fatal("the network should exist after creation")
	}
	created, err = EnsureManagedNetwork(name)
	if err != nil || created {
		t.Fatalf("second ensure must be a no-op: created=%v err=%v", created, err)
	}
}
