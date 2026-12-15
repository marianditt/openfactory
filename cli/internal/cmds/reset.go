package cmds

import (
	"github.com/marianditt/openfactory/cli/internal/dockerx"
	"github.com/marianditt/openfactory/cli/internal/envfile"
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

	if !force {
		what := "configuration and runtime data under " + resolved.Dir
		if !noDocker {
			what += " and OpenFactory Docker artifacts"
		}
		if !Confirm("Delete " + what + "? [y/N]") {
			ui.Warn("Cancelled.")
			return nil
		}
	}

	if !noDocker {
		network := envfile.Get(envfile.Read(resolved.EnvFile()),
			"OPENFACTORY_SANDBOX_NETWORK", "openfactory-sandbox")
		stack := runStack(resolved)
		for _, note := range dockerx.Cleanup(resolved.Dir, stack.ProjectDir, resolved.ComposeFile(), network, keepData) {
			ui.Step("%s", note)
		}
	}

	if missing {
		ui.Plain("No state directory to remove at %s.", resolved.Dir)
		ui.Plain("Run openfactory up to set up again.")
		return nil
	}
	if keepData {
		if err := dockerx.RemoveChildrenExcept(resolved.Dir, "data"); err != nil {
			return err
		}
		ui.OK("Removed generated configuration (kept %s/data)", resolved.Dir)
	} else {
		if err := dockerx.RemoveTree(resolved.Dir); err != nil {
			return err
		}
		ui.OK("Removed %s", resolved.Dir)
	}
	ui.Plain("Run openfactory up to set up again.")
	return nil
}
