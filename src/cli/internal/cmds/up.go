package cmds

import (
	"os"
	"path/filepath"

	"github.com/marianditt/openfactory/cli/internal/bootstrap"
	"github.com/marianditt/openfactory/cli/internal/compose"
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
	if err := ensureSandboxImages(resolved, configuredImages(resolved, envValues)); err != nil {
		return err
	}
	reconcileNetworks(
		envfile.Get(envValues, "OPENFACTORY_AGENT_NETWORK", "openfactory-agent"),
		envfile.Get(envValues, "OPENFACTORY_CHECKS_NETWORK", "openfactory-gate"),
	)

	if err := pullRelease(resolved, stack); err != nil {
		return err
	}
	if err := stack.Run(upArgs(resolved.Dev, foreground)...); err != nil {
		return err
	}
	if !foreground {
		announce(resolved, seeded.CreatedManifest || seeded.CreatedEnv)
	}
	return nil
}

// sandboxImages names the images the sandboxes run in.
type sandboxImages struct {
	agent, gate, quality string
}

func configuredImages(resolved statedir.Resolved, envValues map[string]string) sandboxImages {
	agentImage, gateImage := bootstrap.SandboxImages(resolved.Dev, version.Version)
	qualityImage := product.QualityImage(version.Version)
	if resolved.Dev {
		qualityImage = product.DevQualityImage
	}
	return sandboxImages{
		agent:   envfile.Get(envValues, "OPENFACTORY_AGENT_IMAGE", agentImage),
		gate:    envfile.Get(envValues, "OPENFACTORY_CHECKS_IMAGE", gateImage),
		quality: envfile.Get(envValues, "OPENFACTORY_QUALITY_IMAGE", qualityImage),
	}
}

// ensureSandboxImages builds the images in a checkout and pulls them otherwise.
func ensureSandboxImages(resolved statedir.Resolved, images sandboxImages) error {
	if !resolved.Dev {
		pullMissing(images.agent, images.gate, images.quality)
		return nil
	}
	if err := ensureDevSandboxImage(resolved, "agent", images.agent); err != nil {
		return err
	}
	if err := ensureDevSandboxImage(resolved, "checks", images.gate); err != nil {
		return err
	}
	return ensureDevQualityImage(resolved, images.quality)
}

func pullMissing(images ...string) {
	for _, image := range images {
		if !dockerx.ImageExists(image) {
			ui.Step("pulling sandbox image %s", image)
			if _, err := dockerx.Run("pull", image); err != nil {
				// Not fatal: the stack still comes up, and a run pulls it again.
				ui.Warn("could not pull %s: %v", image, err)
			}
		}
	}
}

// reconcileNetworks brings the sandbox networks to their declared stances.
func reconcileNetworks(agentNetwork, checksNetwork string) {
	// Networks: the agent network must be internal (no egress — the
	// backend's host filter is its only way out), the checks network must have
	// egress (dependency installs, docker-in-docker pulls). Compose cannot
	// flip the flag in place, so a wrong-stance network is removed and the
	// stack recreates it with the declared stance.
	removeStaleNetwork("agent", "internal", agentNetwork, dockerx.WantInternal)
	removeStaleNetwork("checks", "egress enabled", checksNetwork, dockerx.WantEgress)
	// A pre-split install left its egress-enabled `openfactory-sandbox`
	// network behind; the new stack declares its own networks and nothing
	// references that name anymore.
	if legacy := "openfactory-sandbox"; legacy != agentNetwork && legacy != checksNetwork {
		if err := dockerx.RemoveNetwork(legacy); err == nil {
			ui.Step("removed the retired sandbox network %s", legacy)
		}
	}
	// The gate network has no Compose service member (nothing of
	// OpenFactory joins it), and Compose only
	// materializes networks that services reference — so up owns its
	// lifecycle and creates it here.
	if checksNetwork != "" {
		if created, err := dockerx.EnsureManagedNetwork(checksNetwork); err != nil {
			ui.Warn("could not create the checks network %s: %v", checksNetwork, err)
		} else if created {
			ui.Step("created checks network %s (egress enabled)", checksNetwork)
		}
	}
}

func removeStaleNetwork(role, stance, network string, wantInternal bool) {
	if network == "" || !dockerx.NetworkNeedsRecreate(network, wantInternal) {
		return
	}
	ui.Step("recreating %s network %s (%s)", role, network, stance)
	if err := dockerx.RemoveNetwork(network); err != nil {
		ui.Warn("could not remove the stale %s network: %v", role, err)
	}
}

// pullRelease checks the registry answers, then pulls a release's images.
func pullRelease(resolved statedir.Resolved, stack compose.Stack) error {
	if err := dockerx.PreflightRegistry(dockerx.ImageRefsFromCompose(resolved.ComposeFile())); err != nil {
		return err
	}
	if resolved.Dev {
		return nil
	}
	ui.Step("pulling release images")
	return stack.Run("pull")
}

func upArgs(dev, foreground bool) []string {
	// --remove-orphans: a version bump can drop services (v0.3.0 removed the
	// LiteLLM sidecar); without this their containers keep running alongside
	// the new stack, silently holding memory the release no longer uses.
	args := []string{"up", "--remove-orphans"}
	if dev {
		args = append(args, "--build")
	}
	if foreground {
		return append(args, "--abort-on-container-exit")
	}
	return append(args, "-d")
}

func announce(resolved statedir.Resolved, firstBoot bool) {
	api := APIPort(resolved.EnvFile())
	cockpit := CockpitPort(resolved.EnvFile())
	ui.OK("OpenFactory %s is up", version.Version)
	ui.Plain("  cockpit  http://127.0.0.1:%d", cockpit)
	ui.Plain("  api      http://127.0.0.1:%d", api)
	ui.Plain(activationHint(firstBoot))
}

// activationHint is only shown on a first boot: upgrades and re-applies must
// not claim the factory was reset when the existing setup was preserved.
func activationHint(firstBoot bool) string {
	if firstBoot {
		return "The factory boots disconnected: open the cockpit and connect an AI account and a repository."
	}
	return "Existing factory setup and run state were preserved."
}

// ensureDevQualityImage builds the quality analyzer image from the checkout.
// Its context is the backend's sources, which hold the scanner.
func ensureDevQualityImage(resolved statedir.Resolved, image string) error {
	dockerfile := filepath.Join(resolved.Checkout, "docker", "quality", "Dockerfile")
	if _, err := os.Stat(dockerfile); err != nil {
		if !dockerx.ImageExists(image) {
			ui.Warn("image %s is missing and the checkout has no docker/quality/Dockerfile", image)
		}
		return nil
	}
	ui.Step("ensuring quality image %s", image)
	context := filepath.Join(resolved.Checkout, "src", "backend")
	_, err := dockerx.Run("build", "-t", image, "-f", dockerfile, context)
	return err
}

// ensureDevSandboxImage builds one role's sandbox image from the checkout so
// dev runs the current toolchain: docker/agent (the agents' minimal image)
// or docker/checks (the checks' language-neutral image).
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
