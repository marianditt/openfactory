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
	Status         string `json:"status"`
	Version        string `json:"version"`
	Agent          string `json:"agent"`
	AgentRuntime   string `json:"agent_runtime"`
	Model          string `json:"model"`
	ModelConnector string `json:"model_connector"`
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

	writer := tabwriter.NewWriter(os.Stdout, 2, 4, 2, ' ', 0)
	fmt.Fprintln(writer, "SERVICE\tSTATE\tPORTS")
	for _, line := range strings.Split(strings.TrimSpace(out), "\n") {
		if line == "" {
			continue
		}
		var row struct {
			Service string `json:"Service"`
			Name    string `json:"Name"`
			State   string `json:"State"`
			Status  string `json:"Status"`
			Ports   string `json:"Ports"`
		}
		if err := json.Unmarshal([]byte(line), &row); err != nil {
			continue
		}
		name := row.Service
		if name == "" {
			name = row.Name
		}
		state := row.State
		if state == "" {
			state = row.Status
		}
		fmt.Fprintf(writer, "%s\t%s\t%s\n", name, state, row.Ports)
	}
	writer.Flush()

	base := fmt.Sprintf("http://127.0.0.1:%d", APIPort(resolved.EnvFile()))
	if current := getHealth(base); current != nil {
		ui.OK(
			"backend %s (v%s, runtime %s)",
			current.Status, version.StripV(current.Version), current.AgentRuntime,
		)
		ui.Plain("  model %s via %s", current.Model, current.ModelConnector)
	} else {
		ui.Warn("backend not reachable at %s (is the factory up? run openfactory up)", base)
		return nil
	}
	switch pending := getJSON(base + "/api/interrupts?status=pending"); pending {
	case -1:
		ui.Plain("  pending decisions unknown (the inbox is not reachable)")
	case 0:
		ui.Plain("  no pending decisions")
	default:
		ui.Plain("  %d pending decision(s) — answer them in the cockpit inbox", pending)
	}
	return nil
}

// getHealth fetches the backend health with a short timeout.
func getHealth(base string) *health {
	client := &http.Client{Timeout: 3 * time.Second}
	response, err := client.Get(base + "/api/health")
	if err != nil {
		return nil
	}
	defer response.Body.Close()
	if response.StatusCode != 200 {
		return nil
	}
	body, err := io.ReadAll(response.Body)
	if err != nil {
		return nil
	}
	var payload health
	if err := json.Unmarshal(body, &payload); err != nil {
		return nil
	}
	return &payload
}

// getJSON counts a JSON array response; -1 means unreachable.
func getJSON(url string) int {
	client := &http.Client{Timeout: 3 * time.Second}
	response, err := client.Get(url)
	if err != nil {
		return -1
	}
	defer response.Body.Close()
	if response.StatusCode != 200 {
		return -1
	}
	body, err := io.ReadAll(response.Body)
	if err != nil {
		return -1
	}
	var items []map[string]any
	if err := json.Unmarshal(body, &items); err != nil {
		return -1
	}
	return len(items)
}
