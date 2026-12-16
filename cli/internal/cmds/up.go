package cmds

import (
	"os"
	"path/filepath"

	"github.com/marianditt/openfactory/cli/internal/bootstrap"
	"github.com/marianditt/openfactory/cli/internal/dockerx"
	"github.com/marianditt/openfactory/cli/internal/envfile"
	"github.com/marianditt/openfactory/cli/internal/product"
	"github.com/marianditt/openfactory/cli/internal/statedir"
	"github.com/marianditt/openfactory/cli/internal/ui"
	"github.com/marianditt/openfactory/cli/internal/version"
)

// Up initializes the factory on first run, then starts or updates the
// stack. Pull-based in prod (images come from ghcr, never built), build-based
// in dev (the checkout's compose file with local contexts).
func Up(flags Flags, foreground bool) error {
	resolved, err := Resolve(flags)
	if err != nil {
		return err
	}
	if err := dockerx.Available(); err != nil {
		return err
	}
	if err := bootstrap.EnsureTree(resolved.Dir); err != nil {
		return err
	}
	seeded, err := bootstrap.EnsureState(resolved, version.Version)
	if err != nil {
		return err
	}
	printSeeded(seeded.CreatedManifest, seeded.CreatedEnv)
	ui.Step("rendered compose.yaml (openfactory %s)", version.Version)

	stack := runStack(resolved)
	envValues := envfile.Read(resolved.EnvFile())
	sandbox := envfile.Get(envValues, "OPENFACTORY_SANDBOX_IMAGE", product.DevSandboxImage)

	if resolved.Dev {
		if err := ensureDevSandbox(resolved, sandbox); err != nil {
			return err
		}
	} else if !dockerx.ImageExists(sandbox) {
		ui.Step("pulling sandbox image %s", sandbox)
		if _, err := dockerx.Run("pull", sandbox); err != nil {
			// Not fatal: the stack still comes up and a legacy state may pin a
			// local sandbox tag. Runs surface the failure if it persists.
			ui.Warn("could not pull %s: %v", sandbox, err)
		}
	}

	if name := envfile.Get(envValues, "OPENFACTORY_SANDBOX_NETWORK", "openfactory-sandbox"); name != "" {
		if dockerx.SandboxNetworkNeedsRecreate(name) {
			ui.Step("recreating sandbox network %s (egress enabled)", name)
			if err := dockerx.RemoveNetwork(name); err != nil {
				ui.Warn("could not remove the stale sandbox network: %v", err)
			}
		}
	}

	if err := dockerx.PreflightRegistry(dockerx.ImageRefsFromCompose(resolved.ComposeFile())); err != nil {
		return err
	}

	if !resolved.Dev {
		ui.Step("pulling release images")
		if err := stack.Run("pull"); err != nil {
			return err
		}
	}

	// --remove-orphans: a version bump can drop services (v0.3.0 removed the
	// LiteLLM sidecar); without this their containers keep running alongside
	// the new stack, silently holding memory the release no longer uses.
	args := []string{"up", "--remove-orphans"}
	if resolved.Dev {
		args = append(args, "--build")
	}
	if !foreground {
		args = append(args, "-d")
	} else {
		args = append(args, "--abort-on-container-exit")
	}
	if err := stack.Run(args...); err != nil {
		return err
	}
	if !foreground {
		api := APIPort(resolved.EnvFile())
		cockpit := CockpitPort(resolved.EnvFile())
		ui.OK("OpenFactory %s is up", version.Version)
		ui.Plain("  cockpit  http://127.0.0.1:%d", cockpit)
		ui.Plain("  api      http://127.0.0.1:%d", api)
		ui.Plain(activationHint(seeded.CreatedManifest || seeded.CreatedEnv))
	}
	return nil
}

// activationHint is only shown on a first boot: upgrades and re-applies must
// not claim the factory was reset when the existing setup was preserved.
func activationHint(firstBoot bool) string {
	if firstBoot {
		return "The factory boots disconnected: connect a repository and an agent runtime to activate it."
	}
	return "Existing factory setup and run state were preserved."
}

// ensureDevSandbox builds the local sandbox image from the checkout so dev
// runs the current sandbox toolchain.
func ensureDevSandbox(resolved statedir.Resolved, image string) error {
	context := filepath.Join(resolved.Checkout, "docker", "sandbox")
	if _, err := os.Stat(filepath.Join(context, "Dockerfile")); err != nil {
		if dockerx.ImageExists(image) {
			return nil
		}
		ui.Warn("sandbox image %s is missing and the checkout has no docker/sandbox/Dockerfile", image)
		return nil
	}
	ui.Step("ensuring sandbox image %s", image)
	if _, err := dockerx.Run("build", "-t", image, context); err != nil {
		return err
	}
	return nil
}
