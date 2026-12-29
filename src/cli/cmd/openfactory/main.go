// Command openfactory is the factory lifecycle CLI.
//
// It is a single static binary with one job: own the lifecycle — up, down,
// status, doctor, reset, upgrade, uninstall — and otherwise stay out of the
// way. Docker is the only runtime dependency; connecting AI accounts
// and repositories happens in the cockpit.
package main

import (
	"flag"
	"fmt"
	"os"

	"github.com/marianditt/openfactory/cli/internal/assets"
	"github.com/marianditt/openfactory/cli/internal/cmds"
	"github.com/marianditt/openfactory/cli/internal/statedir"
	"github.com/marianditt/openfactory/cli/internal/ui"
	"github.com/marianditt/openfactory/cli/internal/version"
)

const usage = `openfactory %s — a cockpit-driven factory for agentic software development

Usage: openfactory <command> [flags]

Commands:
  up          Initialize the factory on first run, then start or update the stack
  down        Stop the factory stack
  status      Show services, health, version, and pending decisions
  doctor      Check docker, the state directory, and the running services
  reset       Delete generated state and OpenFactory Docker artifacts (never sudo)
  upgrade     Upgrade the CLI binary and the factory stack to the latest release
  uninstall   Remove OpenFactory without remains (never sudo)
  version     Print the installed version
  completion  Print a shell completion script (bash | zsh | fish)

State directory, in order: --state-dir / OPENFACTORY_STATE_DIR, the source
checkout's .openfactory (when run inside one), or
${XDG_DATA_HOME:-~/.local/share}/openfactory.
`

// addStateFlags registers the shared resolution flags on a flag set.
func addStateFlags(set *flag.FlagSet, flags *cmds.Flags) {
	set.StringVar(&flags.StateDir, "state-dir", "", "explicit state directory")
	set.BoolVar(&flags.Dev, "dev", false, "use the source checkout's state directory")
}

// lifecycleCommand registers a command's own flags and returns its action.
type lifecycleCommand func(set *flag.FlagSet) func(cmds.Flags) error

var lifecycle = map[string]lifecycleCommand{
	"up":        upCommand,
	"down":      downCommand,
	"status":    plainCommand(cmds.Status),
	"doctor":    plainCommand(cmds.Doctor),
	"reset":     resetCommand,
	"upgrade":   upgradeCommand,
	"uninstall": uninstallCommand,
}

// plainCommand is a command with no flags beside the state ones.
func plainCommand(action func(cmds.Flags) error) lifecycleCommand {
	return func(*flag.FlagSet) func(cmds.Flags) error { return action }
}

func upCommand(set *flag.FlagSet) func(cmds.Flags) error {
	foreground := set.Bool("foreground", false, "run attached")
	return func(flags cmds.Flags) error { return cmds.Up(flags, *foreground) }
}

func downCommand(set *flag.FlagSet) func(cmds.Flags) error {
	volumes := set.Bool("volumes", false, "also remove volumes")
	return func(flags cmds.Flags) error { return cmds.Down(flags, *volumes) }
}

func resetCommand(set *flag.FlagSet) func(cmds.Flags) error {
	force := set.Bool("force", false, "delete without confirmation")
	keepData := set.Bool("keep-data", false, "keep runtime data and workspaces")
	noDocker := set.Bool("no-docker", false, "skip Docker cleanup")
	return func(flags cmds.Flags) error { return cmds.Reset(flags, *force, *keepData, *noDocker) }
}

func upgradeCommand(set *flag.FlagSet) func(cmds.Flags) error {
	binaryOnly := set.Bool("binary-only", false, "only replace the CLI binary")
	stackOnly := set.Bool("stack-only", false, "only re-apply the current stack")
	return func(flags cmds.Flags) error { return cmds.Upgrade(flags, *binaryOnly, *stackOnly) }
}

func uninstallCommand(set *flag.FlagSet) func(cmds.Flags) error {
	force := set.Bool("force", false, "uninstall without confirmation")
	return func(flags cmds.Flags) error { return cmds.Uninstall(flags, *force) }
}

func main() {
	if len(os.Args) < 2 {
		printUsage()
		os.Exit(2)
	}

	command := os.Args[1]
	args := os.Args[2:]

	switch command {
	case "version":
		printVersion()
	case "completion":
		printCompletion(args)
	case "help", "-h", "--help":
		printUsage()
	default:
		runLifecycle(command, args)
	}
}

func printUsage() {
	fmt.Printf(usage, version.Version)
}

func runLifecycle(command string, args []string) {
	register, ok := lifecycle[command]
	if !ok {
		ui.Fail("unknown command %q", command)
		printUsage()
		os.Exit(2)
	}
	var flags cmds.Flags
	set := flag.NewFlagSet(command, flag.ExitOnError)
	addStateFlags(set, &flags)
	action := register(set)
	set.Parse(args)
	exit(action(flags))
}

func printVersion() {
	fmt.Printf("openfactory %s\n", version.Version)
	if resolved, err := statedir.Resolve("", false); err == nil {
		fmt.Printf("state %s\n", resolved.Dir)
	}
}

func printCompletion(args []string) {
	if len(args) != 1 {
		fmt.Fprintln(os.Stderr, "usage: openfactory completion bash | zsh | fish")
		os.Exit(2)
	}
	script, ok := assets.Completion(args[0])
	if !ok {
		fmt.Fprintf(os.Stderr, "unknown shell %q (bash | zsh | fish)\n", args[0])
		os.Exit(2)
	}
	fmt.Print(script)
}

// exit terminates with the command's result, with a hint on state problems.
func exit(err error) {
	if err != nil {
		ui.Fail("%v", err)
		os.Exit(1)
	}
}
