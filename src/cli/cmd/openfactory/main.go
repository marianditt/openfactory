// Command openfactory is the factory lifecycle CLI.
//
// It is a single static binary with one job: own the lifecycle — up, down,
// status, doctor, reset, upgrade, uninstall — and otherwise stay out of the
// way. Docker is the only runtime dependency; connecting repositories,
// agent runtimes, and models happens in the cockpit.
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

func main() {
	if len(os.Args) < 2 {
		fmt.Printf(usage, version.Version)
		os.Exit(2)
	}

	command := os.Args[1]
	args := os.Args[2:]
	var flags cmds.Flags

	switch command {
	case "up":
		set := flag.NewFlagSet("up", flag.ExitOnError)
		addStateFlags(set, &flags)
		foreground := set.Bool("foreground", false, "run attached")
		set.Parse(args)
		exit(cmds.Up(flags, *foreground))

	case "down":
		set := flag.NewFlagSet("down", flag.ExitOnError)
		addStateFlags(set, &flags)
		volumes := set.Bool("volumes", false, "also remove volumes")
		set.Parse(args)
		exit(cmds.Down(flags, *volumes))

	case "status":
		set := flag.NewFlagSet("status", flag.ExitOnError)
		addStateFlags(set, &flags)
		set.Parse(args)
		exit(cmds.Status(flags))

	case "doctor":
		set := flag.NewFlagSet("doctor", flag.ExitOnError)
		addStateFlags(set, &flags)
		set.Parse(args)
		exit(cmds.Doctor(flags))

	case "reset":
		set := flag.NewFlagSet("reset", flag.ExitOnError)
		addStateFlags(set, &flags)
		force := set.Bool("force", false, "delete without confirmation")
		keepData := set.Bool("keep-data", false, "keep runtime data and workspaces")
		noDocker := set.Bool("no-docker", false, "skip Docker cleanup")
		set.Parse(args)
		exit(cmds.Reset(flags, *force, *keepData, *noDocker))

	case "upgrade":
		set := flag.NewFlagSet("upgrade", flag.ExitOnError)
		addStateFlags(set, &flags)
		binaryOnly := set.Bool("binary-only", false, "only replace the CLI binary")
		stackOnly := set.Bool("stack-only", false, "only re-apply the current stack")
		set.Parse(args)
		exit(cmds.Upgrade(flags, *binaryOnly, *stackOnly))

	case "uninstall":
		set := flag.NewFlagSet("uninstall", flag.ExitOnError)
		addStateFlags(set, &flags)
		force := set.Bool("force", false, "uninstall without confirmation")
		set.Parse(args)
		exit(cmds.Uninstall(flags, *force))

	case "version":
		fmt.Printf("openfactory %s\n", version.Version)
		if resolved, err := statedir.Resolve("", false); err == nil {
			fmt.Printf("state %s\n", resolved.Dir)
		}

	case "completion":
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

	case "help", "-h", "--help":
		fmt.Printf(usage, version.Version)

	default:
		ui.Fail("unknown command %q", command)
		fmt.Printf(usage, version.Version)
		os.Exit(2)
	}
}

// exit terminates with the command's result, with a hint on state problems.
func exit(err error) {
	if err != nil {
		ui.Fail("%v", err)
		os.Exit(1)
	}
}
