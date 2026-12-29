package cmds

import (
	"github.com/marianditt/openfactory/cli/internal/dockerx"
	"github.com/marianditt/openfactory/cli/internal/statedir"
	"github.com/marianditt/openfactory/cli/internal/ui"
)

// Reset deletes the generated state and OpenFactory Docker artifacts. It
// never needs sudo: root-owned leftovers are removed through the Docker
// daemon.
func Reset(flags Flags, force, keepData, noDocker bool) error {
	resolved, err := Resolve(flags)
	if err != nil {
		return err
	}
	missing := !dirExists(resolved.Dir)
	if missing && noDocker {
		ui.Plain("Nothing to reset: %s does not exist.", resolved.Dir)
		return nil
	}

	if !force && !Confirm("Delete "+resetScope(resolved.Dir, keepData, noDocker)+"? [y/N]") {
		ui.Warn("Cancelled.")
		return nil
	}

	if !noDocker {
		cleanupDocker(resolved, keepData)
	}

	if missing {
		ui.Plain("No state directory to remove at %s.", resolved.Dir)
	} else if err := removeState(resolved.Dir, keepData); err != nil {
		return err
	}
	ui.Plain("Run openfactory up to set up again.")
	return nil
}

// resetScope names what a reset is about to delete.
func resetScope(dir string, keepData, noDocker bool) string {
	what := "configuration and runtime data under " + dir
	if noDocker {
		return what
	}
	what += " and OpenFactory Docker artifacts"
	if !keepData {
		what += ", and sign out of your AI accounts"
	}
	return what
}

// cleanupDocker removes the factory's Docker artifacts and reports each step.
func cleanupDocker(resolved statedir.Resolved, keepData bool) {
	stack := runStack(resolved)
	for _, note := range dockerx.Cleanup(
		resolved.Dir, stack.ProjectDir, resolved.ComposeFile(), sandboxNetworks(resolved.EnvFile()), keepData,
	) {
		ui.Step("%s", note)
	}
}

func removeState(dir string, keepData bool) error {
	if keepData {
		if err := dockerx.RemoveChildrenExcept(dir, "data"); err != nil {
			return err
		}
		ui.OK("Removed generated configuration (kept %s/data)", dir)
		return nil
	}
	if err := dockerx.RemoveTree(dir); err != nil {
		return err
	}
	ui.OK("Removed %s", dir)
	return nil
}
