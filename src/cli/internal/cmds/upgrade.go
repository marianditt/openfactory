package cmds

import (
	"os"
	"os/exec"

	"github.com/marianditt/openfactory/cli/internal/release"
	"github.com/marianditt/openfactory/cli/internal/ui"
	"github.com/marianditt/openfactory/cli/internal/version"
)

// Upgrade moves the install to the latest release. By default both halves
// run: the CLI binary replaces itself (checksum-verified), then the NEW
// binary re-applies the stack — it embeds the new version's Compose file and
// pulls the matching images. --binary-only / --stack-only select one half.
func Upgrade(flags Flags, binaryOnly, stackOnly bool) error {
	if stackOnly {
		// Re-apply the current release's stack (a repair path): the running
		// binary knows its own version and re-renders the Compose file.
		return Up(flags, false)
	}

	upgraded, err := upgradeBinary()
	if err != nil || !upgraded {
		return err
	}

	if binaryOnly {
		ui.Plain("The stack still runs %s. Apply it with: openfactory up", version.Version)
		return nil
	}
	return applyWithNewBinary(flags)
}

// upgradeBinary replaces the running binary with a newer release, and reports
// whether there was one.
func upgradeBinary() (bool, error) {
	latest, err := release.Latest()
	if err != nil {
		return false, err
	}
	if latest.TagName == version.Version {
		ui.OK("openfactory %s is already the latest release.", latest.TagName)
		return false, nil
	}
	if !release.Newer(latest.TagName, version.Version) {
		ui.Warn("latest published release is %s; this binary reports %s.",
			latest.TagName, version.Version)
		ui.Plain("A dev build cannot upgrade in place; install a release with the")
		ui.Plain("installer, or rebuild from source.")
		return false, nil
	}

	data, err := release.FetchVerifiedBinary(latest)
	if err != nil {
		return false, err
	}
	if err := release.SelfReplace(data); err != nil {
		return false, err
	}
	ui.OK("upgraded openfactory %s → %s", version.Version, latest.TagName)
	if latest.URL != "" {
		ui.Plain("  release notes %s", latest.URL)
	}
	return true, nil
}

// applyWithNewBinary delegates the stack upgrade to the new binary: it seeds
// the new version's Compose file and pulls the matching images.
func applyWithNewBinary(flags Flags) error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	args := []string{"up"}
	if flags.StateDir != "" {
		args = append(args, "--state-dir", flags.StateDir)
	}
	if flags.Dev {
		args = append(args, "--dev")
	}
	command := exec.Command(exe, args...)
	command.Stdout = os.Stdout
	command.Stderr = os.Stderr
	command.Stdin = os.Stdin
	return command.Run()
}
