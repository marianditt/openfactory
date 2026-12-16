// Package envfile reads the simple KEY=VALUE lines of the generated .env.
// It is deliberately minimal: the file is generated state, never a full
// dotenv implementation.
package envfile

import (
	"os"
	"strings"
)

// Read parses path into a map. Missing files yield an empty map; values keep
// their raw form after optional surrounding quotes are stripped.
func Read(path string) map[string]string {
	values := make(map[string]string)
	raw, err := os.ReadFile(path)
	if err != nil {
		return values
	}
	for _, line := range strings.Split(string(raw), "\n") {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		key, value, found := strings.Cut(line, "=")
		if !found {
			continue
		}
		key = strings.TrimSpace(key)
		value = strings.TrimSpace(value)
		if len(value) >= 2 && (value[0] == '"' || value[0] == '\'') && value[len(value)-1] == value[0] {
			value = value[1 : len(value)-1]
		}
		values[key] = value
	}
	return values
}

// Get returns values[key] or the fallback when unset or empty.
func Get(values map[string]string, key, fallback string) string {
	if value := values[key]; value != "" {
		return value
	}
	return fallback
}

// Upsert replaces (or appends) one KEY=VALUE line, preserving everything
// else. Only the CLI's own version-coupled keys are ever upserted; secrets
// and cockpit-owned settings are never touched.
func Upsert(path, key, value string) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	lines := strings.Split(string(raw), "\n")
	prefix := key + "="
	for index, line := range lines {
		if strings.TrimSpace(line) == prefix+value {
			return nil // already current
		}
		if strings.HasPrefix(strings.TrimSpace(line), prefix) {
			lines[index] = prefix + value
			return os.WriteFile(path, []byte(strings.Join(lines, "\n")), 0o600)
		}
	}
	return os.WriteFile(path, []byte(strings.TrimSpace(string(raw))+"\n"+prefix+value+"\n"), 0o600)
}

// Remove deletes every KEY=VALUE line for key, preserving everything else.
// Used by migrations that retire a legacy key after carrying its value to
// the current one.
func Remove(path, key string) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	prefix := key + "="
	var kept []string
	for _, line := range strings.Split(string(raw), "\n") {
		if strings.HasPrefix(strings.TrimSpace(line), prefix) {
			continue
		}
		kept = append(kept, line)
	}
	content := strings.Join(kept, "\n")
	content = strings.TrimSuffix(content, "\n\n")
	return os.WriteFile(path, []byte(content), 0o600)
}
