package cmds

import (
	"fmt"
	"os"
	"path/filepath"

	"github.com/marianditt/openfactory/cli/internal/dockerx"
	"github.com/marianditt/openfactory/cli/internal/envfile"
	"github.com/marianditt/openfactory/cli/internal/ui"
)

// Uninstall removes OpenFactory without remains: it contains reset (state
// and Docker artifacts) and additionally deletes the CLI binary and the
// installed shell completions. It never needs sudo.
func Uninstall(flags Flags, force bool) error {
	resolved, err := Resolve(flags)
	if err != nil {
		return err
	}
	if resolved.Dev {
		return fmt.Errorf(
			"uninstall refuses a source checkout's state directory.\n" +
				"Inside the checkout run: openfactory reset\n" +
				"The binary itself is removed from the location it runs from.")
	}

	if !force {
		if !Confirm("Uninstall OpenFactory? This stops and removes the factory stack,\n" +
			"deletes " + resolved.Dir + " (all state), the openfactory command,\n" +
			"and its shell completions. [y/N]") {
			ui.Warn("Cancelled.")
			return nil
		}
	}

	network := envfile.Get(envfile.Read(resolved.EnvFile()),
		"OPENFACTORY_SANDBOX_NETWORK", "openfactory-sandbox")
	stack := runStack(resolved)
	for _, note := range dockerx.Cleanup(resolved.Dir, stack.ProjectDir, resolved.ComposeFile(), network, false) {
		ui.Step("%s", note)
	}
	if err := dockerx.RemoveTree(resolved.Dir); err != nil {
		return err
	}
	ui.Step("removed %s", resolved.Dir)

	for _, path := range completionPaths() {
		if _, err := os.Stat(path); err == nil {
			if err := os.Remove(path); err == nil {
				ui.Step("removed %s", path)
			} else {
				ui.Warn("could not remove %s: %v", path, err)
			}
		}
	}

	if exe, err := os.Executable(); err == nil {
		if resolved, err := filepath.EvalSymlinks(exe); err == nil {
			exe = resolved
		}
		if err := os.Remove(exe); err != nil {
			ui.Warn("could not remove the binary at %s: %v", exe, err)
		} else {
			ui.Step("removed %s", exe)
		}
	}

	ui.OK("OpenFactory is uninstalled. Nothing is left on this system.")
	return nil
}

// completionPaths are the user-local completion files the installer writes.
func completionPaths() []string {
	var paths []string
	data := os.Getenv("XDG_DATA_HOME")
	if data == "" {
		if home, err := os.UserHomeDir(); err == nil {
			data = filepath.Join(home, ".local", "share")
		} else {
			data = ".local/share"
		}
	}
	paths = append(paths, filepath.Join(data, "bash-completion", "completions", "openfactory"))
	if home, err := os.UserHomeDir(); err == nil {
		paths = append(paths, filepath.Join(home, ".zfunc", "_openfactory"))
		paths = append(paths, filepath.Join(home, ".config", "fish", "completions", "openfactory.fish"))
	}
	return paths
}
