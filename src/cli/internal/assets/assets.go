// Package assets embeds the single Compose stack template shared by dev and
// release. CI renders the GitHub Release `compose.yaml` asset from the same
// template that `openfactory up` uses.
package assets

import (
	_ "embed"
	"strings"
)

//go:embed compose.yaml
var composeTemplate string

//go:embed manifest.yaml
var manifest string

//go:embed completions/openfactory.bash
var completionBash string

//go:embed completions/openfactory.zsh
var completionZsh string

//go:embed completions/openfactory.fish
var completionFish string

// VersionPlaceholder marks every version-pinned reference in the Compose
// template.
const VersionPlaceholder = "__VERSION__"

// ReleaseCompose returns the release stack with the version baked in.
func ReleaseCompose(version string) string { return renderCompose(version, false) }

// DevCompose returns the stack with local build contexts for a source checkout.
func DevCompose(version string) string { return renderCompose(version, true) }

func renderCompose(version string, dev bool) string {
	out := strings.ReplaceAll(composeTemplate, VersionPlaceholder, version)
	// Strip the renderer's source markers from both variants.
	out = strings.ReplaceAll(out, "    # __BACKEND_SOURCE__\n", "")
	out = strings.ReplaceAll(out, "    # __COCKPIT_SOURCE__\n", "")
	out = strings.ReplaceAll(out, "      # __SELF_IMAGE__\n", "")
	if dev {
		out = strings.Replace(
			out,
			"    image: ghcr.io/marianditt/openfactory-backend:"+version+"\n",
			"    build: ${OPENFACTORY_BACKEND_CONTEXT:-./src/backend}\n"+
				"    image: ${OPENFACTORY_BACKEND_IMAGE:-openfactory-backend:dev}\n",
			1,
		)
		out = strings.Replace(
			out,
			"    image: ghcr.io/marianditt/openfactory-cockpit:"+version+"\n",
			"    build: ${OPENFACTORY_COCKPIT_CONTEXT:-./src/frontend}\n"+
				"    image: ${OPENFACTORY_COCKPIT_IMAGE:-openfactory-cockpit:dev}\n",
			1,
		)
		out = strings.Replace(
			out,
			"      OPENFACTORY_SELF_IMAGE: ghcr.io/marianditt/openfactory-backend:"+version+"\n",
			"",
			1,
		)
	}
	return out
}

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
