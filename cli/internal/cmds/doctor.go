package cmds

import (
	"fmt"
	"net/http"
	"os"
	"path/filepath"
	"text/tabwriter"
	"time"

	"github.com/marianditt/openfactory/cli/internal/dockerx"
	"github.com/marianditt/openfactory/cli/internal/statedir"
	"github.com/marianditt/openfactory/cli/internal/ui"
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
	var rows []doctorRow
	add := func(level, name, detail string) {
		rows = append(rows, doctorRow{level, name, detail})
	}

	if err := dockerx.Available(); err != nil {
		add("fail", "docker", err.Error())
	} else {
		add("ok", "docker", "reachable")
	}
	if compose, err := dockerx.ComposeAvailable(); err == nil {
		add("ok", "docker compose", compose)
	} else {
		add("fail", "docker compose", err.Error())
	}

	if writable(resolved.Dir) {
		add("ok", "state dir", resolved.Dir)
	} else {
		add("fail", "state dir", resolved.Dir+" is not writable by the current user (root-owned?)")
	}

	required := []struct {
		name string
		path string
	}{
		{"manifest", filepath.Join(resolved.Dir, statedir.ManifestName)},
		{"env file", resolved.EnvFile()},
		{"compose stack", resolved.ComposeFile()},
		{"gateway config", filepath.Join(resolved.Dir, "docker", "litellm", "config.yaml")},
	}
	for _, item := range required {
		if _, err := os.Stat(item.path); err == nil {
			add("ok", item.name, item.path)
		} else {
			add("fail", item.name, "missing (run openfactory up)")
		}
	}

	base := fmt.Sprintf("http://127.0.0.1:%d", APIPort(resolved.EnvFile()))
	if current := getHealth(base); current != nil {
		add("ok", "backend", fmt.Sprintf("%s — v%s, runtime %s", base, current.Version, current.AgentRuntime))
	} else {
		add("warn", "backend", base+" is not reachable (is the factory up?)")
	}
	if reachable("http://127.0.0.1:4000/health/liveliness") {
		add("ok", "model gateway", "http://127.0.0.1:4000 answers")
	} else {
		add("warn", "model gateway", "http://127.0.0.1:4000 is not reachable (is the factory up?)")
	}
	if pending := getJSON(base + "/api/interrupts?status=pending"); pending > 0 {
		add("warn", "inbox", fmt.Sprintf("%d pending decision(s)", pending))
	} else {
		add("ok", "inbox", "no pending decisions")
	}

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

func reachable(url string) bool {
	client := &http.Client{Timeout: 3 * time.Second}
	response, err := client.Get(url)
	if err != nil {
		return false
	}
	defer response.Body.Close()
	return response.StatusCode == 200
}
