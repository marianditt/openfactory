package cmds

import (
	"fmt"
	"os"
	"path/filepath"
	"text/tabwriter"

	"github.com/marianditt/openfactory/cli/internal/dockerx"
	"github.com/marianditt/openfactory/cli/internal/statedir"
	"github.com/marianditt/openfactory/cli/internal/ui"
	"github.com/marianditt/openfactory/cli/internal/version"
)

// doctorRow is one check result.
type doctorRow struct {
	level  string // ok | warn | fail
	name   string
	detail string
}

// Doctor checks Docker, the state directory, the generated files, and the
// running services. Read-only; exit code 1 when anything fails.
func Doctor(flags Flags) error {
	resolved, err := Resolve(flags)
	if err != nil {
		return err
	}
	var rows doctorRows
	rows.checkDocker()
	rows.checkState(resolved)
	rows.checkServices(resolved.EnvFile())
	return rows.report()
}

// doctorRows collects the check results in the order they ran.
type doctorRows []doctorRow

func (rows *doctorRows) add(level, name, detail string) {
	*rows = append(*rows, doctorRow{level, name, detail})
}

func (rows *doctorRows) checkDocker() {
	if err := dockerx.Available(); err != nil {
		rows.add("fail", "docker", err.Error())
	} else {
		rows.add("ok", "docker", "reachable")
	}
	if compose, err := dockerx.ComposeAvailable(); err == nil {
		rows.add("ok", "docker compose", compose)
	} else {
		rows.add("fail", "docker compose", err.Error())
	}
}

func (rows *doctorRows) checkState(resolved statedir.Resolved) {
	if writable(resolved.Dir) {
		rows.add("ok", "state dir", resolved.Dir)
	} else {
		rows.add("fail", "state dir", resolved.Dir+" is not writable by the current user (root-owned?)")
	}

	required := []struct {
		name string
		path string
	}{
		{"manifest", filepath.Join(resolved.Dir, statedir.ManifestName)},
		{"env file", resolved.EnvFile()},
		{"compose stack", resolved.ComposeFile()},
	}
	for _, item := range required {
		if _, err := os.Stat(item.path); err == nil {
			rows.add("ok", item.name, item.path)
		} else {
			rows.add("fail", item.name, "missing (run openfactory up)")
		}
	}
}

func (rows *doctorRows) checkServices(envFile string) {
	base := fmt.Sprintf("http://127.0.0.1:%d", APIPort(envFile))
	if current := getHealth(base); current != nil {
		rows.add("ok", "backend", fmt.Sprintf("%s — v%s", base, version.StripV(current.Version)))
	} else {
		rows.add("warn", "backend", base+" is not reachable (is the factory up?)")
	}
	switch pending := getJSON(base + "/api/interrupts?status=pending"); pending {
	case -1:
		rows.add("warn", "inbox", "unknown (the backend is not reachable)")
	case 0:
		rows.add("ok", "inbox", "no pending decisions")
	default:
		rows.add("warn", "inbox", fmt.Sprintf("%d pending decision(s)", pending))
	}
}

// report prints the table and fails when any check did.
func (rows doctorRows) report() error {
	writer := tabwriter.NewWriter(os.Stdout, 2, 4, 2, ' ', 0)
	fmt.Fprintln(writer, "CHECK\tSTATUS\tDETAIL")
	failed := false
	for _, row := range rows {
		if row.level == "fail" {
			failed = true
		}
		fmt.Fprintf(writer, "%s\t%s\t%s\n", row.name, row.level, row.detail)
	}
	writer.Flush()

	if failed {
		return fmt.Errorf("some checks failed")
	}
	ui.OK("all checks passed")
	return nil
}

func writable(dir string) bool {
	probe := filepath.Join(dir, ".doctor-write-test")
	if err := os.WriteFile(probe, nil, 0o644); err != nil {
		return false
	}
	os.Remove(probe)
	return true
}
