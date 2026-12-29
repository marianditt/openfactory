// Package dockerx wraps the docker CLI: requirement checks, label-swept
// cleanup for reset/uninstall, the sandbox network reconcile, registry
// preflight, and — critically — path deletion that never needs sudo. When
// the invoking user cannot delete root-owned leftovers (created by Docker
// before the state tree was pre-created), a throwaway busybox container
// removes them through the daemon instead.
package dockerx

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/marianditt/openfactory/cli/internal/compose"
)

// ManagedLabel marks everything OpenFactory created, so reset and uninstall
// can sweep it even when the generated Compose file is already gone.
const ManagedLabel = "openfactory.managed=true"

// ProjectName is the fixed Compose project of the factory (see compose.Stack).
var ProjectName = compose.ProjectName

// wipeImage removes root-owned leftovers through the Docker daemon.
const wipeImage = "busybox:stable"

// run executes a docker command, capturing output.
func run(args ...string) (string, error) {
	command := exec.Command("docker", args...)
	var stdout, stderr strings.Builder
	command.Stdout = &stdout
	command.Stderr = &stderr
	err := command.Run()
	if err != nil {
		return stdout.String(), fmt.Errorf("%w: %s", err, strings.TrimSpace(stderr.String()))
	}
	return stdout.String(), nil
}

// Run executes a docker command and returns its output.
func Run(args ...string) (string, error) { return run(args...) }

// Available reports whether the docker CLI exists and the daemon answers.
func Available() error {
	if _, err := exec.LookPath("docker"); err != nil {
		return fmt.Errorf("docker was not found on PATH")
	}
	if _, err := run("version", "--format", "{{.Server.Version}}"); err != nil {
		return fmt.Errorf("the Docker daemon is not reachable (%s)", err)
	}
	return nil
}

// ComposeAvailable reports whether the compose CLI plugin answers.
func ComposeAvailable() (string, error) {
	out, err := run("compose", "version", "--short")
	if err != nil {
		return "", fmt.Errorf("docker compose is not available")
	}
	return strings.TrimSpace(out), nil
}

// ImageExists reports whether an image reference is present locally.
func ImageExists(ref string) bool {
	_, err := run("image", "inspect", ref)
	return err == nil
}

// registryDenied reports whether a pull would fail because of a stale
// registry login: a bad credential makes registries deny even public images.
func registryDenied(ref string) bool {
	command := exec.Command("docker", "manifest", "inspect", ref)
	output, err := command.CombinedOutput()
	if err == nil {
		return false
	}
	lowered := strings.ToLower(string(output))
	return strings.Contains(lowered, "denied") || strings.Contains(lowered, "unauthorized")
}

// PreflightRegistry fails fast on images that cannot be pulled because of
// a stale ghcr.io login, with the fix spelled out, instead of letting
// compose die with a raw registry error mid-up.
func PreflightRegistry(images []string) error {
	for _, image := range images {
		if ImageExists(image) {
			continue
		}
		if !registryDenied(image) {
			continue
		}
		return fmt.Errorf(
			"%s could not be pulled: the registry denied access.\n"+
				"This is usually a stale ghcr.io login, not a missing image:\n"+
				"  docker logout ghcr.io\n"+
				"then run openfactory up again.\n"+
				"For private ghcr images, sign in again: docker login ghcr.io", image)
	}
	return nil
}

// ImageRefsFromCompose extracts the image references a stack file pins.
func ImageRefsFromCompose(path string) []string {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil
	}
	pattern := regexp.MustCompile(`(?m)^\s*image:\s*(\S+)`)
	var refs []string
	for _, line := range strings.Split(string(raw), "\n") {
		if match := pattern.FindStringSubmatch(line); match != nil {
			refs = append(refs, strings.Trim(match[1], `"'`))
		}
	}
	return refs
}

// The egress stances a sandbox network must have. The agent network is
// internal — no route to the internet, the backend's host filter is
// the only way out. The checks network has egress — dependency pulls
// and docker-in-docker image fetches need it.
const (
	WantInternal = true
	WantEgress   = false
)

// NetworkNeedsRecreate reports whether the named network exists with the
// wrong egress stance: Compose cannot flip `internal` in place, so `up`
// removes the stale network and lets the stack recreate it with the
// declared stance. A missing network needs no recreate.
func NetworkNeedsRecreate(name string, wantInternal bool) bool {
	out, err := run("network", "inspect", name, "--format", "{{.Internal}}")
	if err != nil {
		return false
	}
	internal := strings.TrimSpace(out) == "true"
	return internal != wantInternal
}

// NetworkExists reports whether the named Docker network is present.
func NetworkExists(name string) bool {
	_, err := run("network", "inspect", name)
	return err == nil
}

// EnsureManagedNetwork creates the network when missing, labeled so reset's
// sweeps remove it with the rest of the factory's Docker artifacts.
//
// The gate network has no Compose service member — nothing of
// OpenFactory joins it — and Compose only
// materializes networks that services reference. `up` therefore creates it
// here; sandbox containers attach by name. Returns whether it created.
func EnsureManagedNetwork(name string) (bool, error) {
	if NetworkExists(name) {
		return false, nil
	}
	_, err := run("network", "create", "--label", ManagedLabel, name)
	return err == nil, err
}

// RemoveNetwork removes a network, best effort.
func RemoveNetwork(name string) error {
	_, err := run("network", "rm", name)
	return err
}

// lines splits command output into trimmed non-empty lines.
func lines(out string) []string {
	var result []string
	for _, line := range strings.Split(out, "\n") {
		if trimmed := strings.TrimSpace(line); trimmed != "" {
			result = append(result, trimmed)
		}
	}
	return result
}

// Cleanup removes OpenFactory Docker artifacts: the Compose stack, then
// anything still carrying the managed label (containers, networks, images,
// volumes). It is best effort — reset proceeds even when parts fail — and
// reports what it did through the returned notes. projectDir is where the
// stack file's relative paths resolve (the checkout in dev, the state
// directory otherwise). networks are every sandbox network the state may
// have created, current names first and legacy ones after (a pre-split
// install created `openfactory-sandbox`).
func Cleanup(stateDir, projectDir, composeFile string, networks []string, keepData bool) []string {
	notes := composeDown(projectDir, composeFile, keepData)
	notes = append(notes, removeContainers()...)
	notes = append(notes, removeNetworks(networks)...)
	notes = append(notes, removeImages()...)
	if !keepData {
		notes = append(notes, removeVolumes()...)
	}
	return notes
}

// composeDown removes the stack, when its file is still there.
func composeDown(projectDir, composeFile string, keepData bool) []string {
	if _, err := os.Stat(composeFile); err != nil {
		return nil
	}
	args := []string{"compose", "-f", composeFile, "--project-directory", projectDir,
		"down", "--remove-orphans", "--rmi", "all"}
	if !keepData {
		args = append(args, "--volumes")
	}
	if _, err := run(args...); err != nil {
		return []string{fmt.Sprintf("compose cleanup incomplete: %v", err)}
	}
	return []string{"removed the Compose stack (containers/networks/volumes/images)"}
}

func removeContainers() []string {
	ids := lines(mustRun("ps", "-aq", "--filter", "label="+ManagedLabel))
	if len(ids) == 0 {
		return nil
	}
	if _, err := run(append([]string{"rm", "-f"}, ids...)...); err != nil {
		return []string{fmt.Sprintf("could not remove managed containers: %v", err)}
	}
	return []string{fmt.Sprintf("removed %d OpenFactory-managed container(s)", len(ids))}
}

func removeNetworks(networks []string) []string {
	var notes []string
	managed := map[string]bool{}
	for _, name := range networks {
		if name != "" {
			managed[name] = true
		}
	}
	for _, name := range lines(mustRun("network", "ls", "-q", "--filter", "label="+ManagedLabel)) {
		managed[name] = true
	}
	for name := range managed {
		if _, err := run("network", "rm", name); err == nil {
			notes = append(notes, fmt.Sprintf("removed Docker network %s", name))
		}
	}
	return notes
}

func removeImages() []string {
	var notes []string
	images := map[string]bool{
		// Current split images.
		"openfactory-agent:dev":   true,
		"openfactory-gate:dev":    true,
		"openfactory-quality:dev": true,
		// Retired names kept here so `reset` still sweeps them from older
		// installs (the pre-split image and the anticipated names early
		// cleanups listed).
		"openfactory-sandbox:dev": true,
		"openfactory-egress:dev":  true,
	}
	for _, id := range lines(mustRun("images", "-q", "--filter", "label="+ManagedLabel)) {
		images[id] = true
	}
	for image := range images {
		if _, err := run("image", "rm", "-f", image); err == nil {
			notes = append(notes, fmt.Sprintf("removed Docker image %s", image))
		}
	}
	return notes
}

// removeVolumes removes the stack's own volumes, and the ones holding the
// user's AI logins. Docker combines two label filters with "and", so each has
// its own query.
func removeVolumes() []string {
	var ids []string
	for _, label := range []string{"com.docker.compose.project=" + ProjectName, ManagedLabel} {
		ids = append(ids, lines(mustRun("volume", "ls", "-q", "--filter", "label="+label))...)
	}
	if len(ids) == 0 {
		return nil
	}
	if _, err := run(append([]string{"volume", "rm", "-f"}, ids...)...); err != nil {
		return nil
	}
	return []string{fmt.Sprintf("removed %d Docker volume(s)", len(ids))}
}

// mustRun runs docker ignoring failures, for label sweeps that are expected
// to be empty.
func mustRun(args ...string) string {
	out, _ := run(args...)
	return out
}

// RemoveTree deletes path as the invoking user; when permissions forbid it
// (root-owned leftovers from older installs), a throwaway busybox container
// wipes the contents through the Docker daemon first. Never sudo.
func RemoveTree(path string) error {
	if _, err := os.Stat(path); errorsIsNotExist(err) {
		return nil
	}
	if err := os.RemoveAll(path); err == nil {
		return nil
	}
	if err := wipeViaDocker(path); err != nil {
		return fmt.Errorf(
			"could not remove %s without sudo: %v\n"+
				"Ensure the Docker daemon is running (it removes root-owned\n"+
				"leftovers in your stead) and try again", path, err)
	}
	// The container wiped the contents; the (now empty) directory itself is
	// removable by the user because its parent is writable.
	return os.RemoveAll(path)
}

// RemoveChildrenExcept removes everything inside dir except one child.
func RemoveChildrenExcept(dir, keep string) error {
	entries, err := os.ReadDir(dir)
	if err != nil {
		return RemoveTree(dir)
	}
	for _, entry := range entries {
		if entry.Name() == keep {
			continue
		}
		if err := RemoveTree(filepath.Join(dir, entry.Name())); err != nil {
			return err
		}
	}
	return nil
}

func errorsIsNotExist(err error) bool {
	return err != nil && os.IsNotExist(err)
}

// wipeViaDocker removes the contents of path through a busybox container.
// Docker creates missing bind-mount sources root-owned — the exact failure
// this works around — so the path must already exist.
func wipeViaDocker(path string) error {
	if _, err := os.Stat(path); err != nil {
		return err
	}
	if !ImageExists(wipeImage) {
		if _, err := run("pull", wipeImage); err != nil {
			return fmt.Errorf("could not pull %s: %v", wipeImage, err)
		}
	}
	script := "rm -rf /wipe/* /wipe/.[!.]* /wipe/..?*"
	_, err := run("run", "--rm", "-v", path+":/wipe", wipeImage, "sh", "-c", script)
	return err
}
