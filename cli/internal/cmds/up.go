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
	agentImage := envfile.Get(envValues, "OPENFACTORY_AGENT_IMAGE", product.DevAgentImage)
	gateImage := envfile.Get(envValues, "OPENFACTORY_CHECKS_IMAGE", product.DevGateImage)
	agentNetwork := envfile.Get(envValues, "OPENFACTORY_AGENT_NETWORK", "openfactory-agent")
	checksNetwork := envfile.Get(envValues, "OPENFACTORY_CHECKS_NETWORK", "openfactory-gate")

	if resolved.Dev {
		if err := ensureDevSandboxImage(resolved, "agent", agentImage); err != nil {
			return err
		}
		if err := ensureDevSandboxImage(resolved, "checks", gateImage); err != nil {
			return err
		}
	} else {
		for _, image := range []string{agentImage, gateImage} {
			if !dockerx.ImageExists(image) {
				ui.Step("pulling sandbox image %s", image)
				if _, err := dockerx.Run("pull", image); err != nil {
					// Not fatal: the stack still comes up and a legacy state may pin a
					// local sandbox tag. Runs surface the failure if it persists.
					ui.Warn("could not pull %s: %v", image, err)
				}
			}
		}
	}

	// Networks: the agent network must be internal (no egress — the gateway
	// proxy is its only reachable member), the checks network must have
	// egress (dependency installs, docker-in-docker pulls). Compose cannot
	// flip the flag in place, so a wrong-stance network is removed and the
	// stack recreates it with the declared stance.
	if agentNetwork != "" && dockerx.NetworkNeedsRecreate(agentNetwork, dockerx.WantInternal) {
		ui.Step("recreating agent network %s (internal)", agentNetwork)
		if err := dockerx.RemoveNetwork(agentNetwork); err != nil {
			ui.Warn("could not remove the stale agent network: %v", err)
		}
	}
	if checksNetwork != "" && dockerx.NetworkNeedsRecreate(checksNetwork, dockerx.WantEgress) {
		ui.Step("recreating checks network %s (egress enabled)", checksNetwork)
		if err := dockerx.RemoveNetwork(checksNetwork); err != nil {
			ui.Warn("could not remove the stale checks network: %v", err)
		}
	}
	// A pre-split install left its egress-enabled `openfactory-sandbox`
	// network behind; the new stack declares its own networks and nothing
	// references that name anymore.
	if legacy := "openfactory-sandbox"; legacy != agentNetwork && legacy != checksNetwork {
		if err := dockerx.RemoveNetwork(legacy); err == nil {
			ui.Step("removed the retired sandbox network %s", legacy)
		}
	}
	// The gate network has no Compose service member (the gate never gets a
	// model token, so nothing of OpenFactory joins it), and Compose only
	// materializes networks that services reference — so up owns its
	// lifecycle and creates it here.
	if checksNetwork != "" {
		if created, err := dockerx.EnsureManagedNetwork(checksNetwork); err != nil {
			ui.Warn("could not create the checks network %s: %v", checksNetwork, err)
		} else if created {
			ui.Step("created checks network %s (egress enabled)", checksNetwork)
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

// ensureDevSandboxImage builds one role's sandbox image from the checkout so
// dev runs the current toolchain: docker/agent (the minimal OpenCode image)
// or docker/checks (the gate's repo toolchain).
func ensureDevSandboxImage(resolved statedir.Resolved, role, image string) error {
	context := filepath.Join(resolved.Checkout, "docker", role)
	if _, err := os.Stat(filepath.Join(context, "Dockerfile")); err != nil {
		if dockerx.ImageExists(image) {
			return nil
		}
		ui.Warn("sandbox image %s is missing and the checkout has no docker/%s/Dockerfile", image, role)
		return nil
	}
	ui.Step("ensuring sandbox image %s", image)
	if _, err := dockerx.Run("build", "-t", image, context); err != nil {
		return err
	}
	return nil
}
