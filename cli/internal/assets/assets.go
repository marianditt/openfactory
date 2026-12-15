// Package assets embeds the release stack files the CLI seeds into the
// state directory. They are the single source: CI renders the GitHub
// Release `compose.yaml` asset from the same template, and a backend test
// guards the LiteLLM config against drift from the backend's own renderer.
package assets

import (
	_ "embed"
	"strings"
)

//go:embed compose.release.yaml
var releaseCompose string

//go:embed litellm-config.yaml
var litellmConfig string

//go:embed manifest.yaml
var manifest string

//go:embed completions/openfactory.bash
var completionBash string

//go:embed completions/openfactory.zsh
var completionZsh string

//go:embed completions/openfactory.fish
var completionFish string

// VersionPlaceholder marks every version-pinned reference in the release
// Compose template.
const VersionPlaceholder = "__VERSION__"

// ReleaseCompose returns the release stack with the version baked in.
func ReleaseCompose(version string) string {
	return strings.ReplaceAll(releaseCompose, VersionPlaceholder, version)
}

// LiteLLMConfig returns the default model gateway config. It matches what
// the backend renders for the default connector.
func LiteLLMConfig() string { return litellmConfig }

// Manifest returns the minimal factory manifest seeded on first run.
func Manifest() string { return manifest }

// Completion returns the shell completion script for bash, zsh, or fish.
func Completion(shell string) (string, bool) {
	switch shell {
	case "bash":
		return completionBash, true
	case "zsh":
		return completionZsh, true
	case "fish":
		return completionFish, true
	default:
		return "", false
	}
}
