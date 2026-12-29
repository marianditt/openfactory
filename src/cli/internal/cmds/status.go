package cmds

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"text/tabwriter"
	"time"

	"github.com/marianditt/openfactory/cli/internal/ui"
	"github.com/marianditt/openfactory/cli/internal/version"
)

// health is the backend's /api/health payload.
type health struct {
	Status  string `json:"status"`
	Version string `json:"version"`
}

// Status shows the Compose services, backend health, and pending decisions.
func Status(flags Flags) error {
	resolved, err := Resolve(flags)
	if err != nil {
		return err
	}
	stack := runStack(resolved)
	out, err := stack.Output("ps", "--format", "json")
	if err != nil {
		return fmt.Errorf("could not inspect the stack: %v", err)
	}

	printServices(out)

	base := fmt.Sprintf("http://127.0.0.1:%d", APIPort(resolved.EnvFile()))
	if current := getHealth(base); current != nil {
		ui.OK("backend %s (v%s)", current.Status, version.StripV(current.Version))
	} else {
		ui.Warn("backend not reachable at %s (is the factory up? run openfactory up)", base)
		return nil
	}
	printPending(base)
	return nil
}

// printServices renders the line-delimited JSON of `compose ps` as a table.
func printServices(out string) {
	writer := tabwriter.NewWriter(os.Stdout, 2, 4, 2, ' ', 0)
	fmt.Fprintln(writer, "SERVICE\tSTATE\tPORTS")
	for _, line := range strings.Split(strings.TrimSpace(out), "\n") {
		if line == "" {
			continue
		}
		var row serviceRow
		if err := json.Unmarshal([]byte(line), &row); err != nil {
			continue
		}
		fmt.Fprintf(writer, "%s\t%s\t%s\n",
			firstSet(row.Service, row.Name), firstSet(row.State, row.Status), row.Ports)
	}
	writer.Flush()
}

// serviceRow is one service of `compose ps --format json`.
type serviceRow struct {
	Service string `json:"Service"`
	Name    string `json:"Name"`
	State   string `json:"State"`
	Status  string `json:"Status"`
	Ports   string `json:"Ports"`
}

func firstSet(value, fallback string) string {
	if value != "" {
		return value
	}
	return fallback
}

func printPending(base string) {
	switch pending := getJSON(base + "/api/interrupts?status=pending"); pending {
	case -1:
		ui.Plain("  pending decisions unknown (the inbox is not reachable)")
	case 0:
		ui.Plain("  no pending decisions")
	default:
		ui.Plain("  %d pending decision(s) — answer them in the cockpit inbox", pending)
	}
}

// getHealth fetches the backend health with a short timeout.
func getHealth(base string) *health {
	body, ok := getBody(base + "/api/health")
	if !ok {
		return nil
	}
	var payload health
	if err := json.Unmarshal(body, &payload); err != nil {
		return nil
	}
	return &payload
}

// getBody fetches a successful response's body with a short timeout.
func getBody(url string) ([]byte, bool) {
	client := &http.Client{Timeout: 3 * time.Second}
	response, err := client.Get(url)
	if err != nil {
		return nil, false
	}
	defer response.Body.Close()
	if response.StatusCode != 200 {
		return nil, false
	}
	body, err := io.ReadAll(response.Body)
	return body, err == nil
}

// getJSON counts a JSON array response; -1 means unreachable.
func getJSON(url string) int {
	body, ok := getBody(url)
	if !ok {
		return -1
	}
	var items []map[string]any
	if err := json.Unmarshal(body, &items); err != nil {
		return -1
	}
	return len(items)
}
