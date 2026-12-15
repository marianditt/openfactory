// Package cmds implements the openfactory commands. The CLI is a thin
// orchestrator: Docker runs everything, the cockpit/backend own setup, and
// these commands own the lifecycle only.
package cmds

import (
	"bufio"
	"fmt"
	"os"
	"strconv"
	"strings"

	"github.com/marianditt/openfactory/cli/internal/compose"
	"github.com/marianditt/openfactory/cli/internal/envfile"
	"github.com/marianditt/openfactory/cli/internal/statedir"
	"github.com/marianditt/openfactory/cli/internal/ui"
)

// Flags are the shared resolution flags every command accepts.
type Flags struct {
	StateDir string
	Dev      bool
}

// Resolve applies the state-directory rule.
func Resolve(flags Flags) (statedir.Resolved, error) {
	resolved, err := statedir.Resolve(flags.StateDir, flags.Dev)
	if err != nil {
		return resolved, err
	}
	if !resolved.Dev {
		ui.Step("state %s", resolved.Dir)
	} else {
		ui.Step("dev state %s (checkout %s)", resolved.Dir, resolved.Checkout)
	}
	return resolved, nil
}

// APIPort and CockpitPort read the generated env, falling back to defaults.
func APIPort(envFile string) int {
	values := envfile.Read(envFile)
	port, err := strconv.Atoi(envfile.Get(values, "OPENFACTORY_API_PORT", "8000"))
	if err != nil {
		return 8000
	}
	return port
}

// CockpitPort is the cockpit's published port from the generated env.
func CockpitPort(envFile string) int {
	values := envfile.Read(envFile)
	port, err := strconv.Atoi(envfile.Get(values, "OPENFACTORY_COCKPIT_PORT", "5173"))
	if err != nil {
		return 5173
	}
	return port
}

// Confirm asks a yes/no question on a real terminal; --force callers skip it.
func Confirm(question string) bool {
	fmt.Printf("%s ", question)
	reader := bufio.NewReader(os.Stdin)
	answer, err := reader.ReadString('\n')
	if err != nil {
		return false
	}
	switch strings.ToLower(strings.TrimSpace(answer)) {
	case "y", "yes":
		return true
	default:
		return false
	}
}

// printSeeded reports what up generated on first contact.
func printSeeded(manifest, env, gateway bool) {
	if manifest {
		ui.Step("created openfactory.yaml (factory manifest)")
	}
	if env {
		ui.Step("created .env (random gateway secrets, empty connector secrets)")
	}
	if gateway {
		ui.Step("created docker/litellm/config.yaml (default model gateway)")
	}
}

// dirExists reports whether the path exists (any entry type).
func dirExists(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

// runStack is the Compose handle for a resolved state directory.
func runStack(resolved statedir.Resolved) compose.Stack {
	return compose.New(resolved)
}
