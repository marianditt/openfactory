// Package product names the published OpenFactory artifacts.
//
// One release version tags everything: the CLI binary, the backend, cockpit,
// and sandbox images, and the release Compose file. Third-party images
// (Postgres, LiteLLM) are pinned independently inside the Compose file.
package product

const (
	// RepoSlug is the GitHub repository releases are published to.
	RepoSlug = "marianditt/openfactory"

	// Registry hosts the release images.
	Registry = "ghcr.io/marianditt"

	backendRef = Registry + "/openfactory-backend:"
	cockpitRef = Registry + "/openfactory-cockpit:"
	sandboxRef = Registry + "/openfactory-sandbox:"
)

// BackendImage returns the backend image reference for a release version.
func BackendImage(v string) string { return backendRef + v }

// CockpitImage returns the cockpit image reference for a release version.
func CockpitImage(v string) string { return cockpitRef + v }

// SandboxImage returns the sandbox image reference for a release version.
func SandboxImage(v string) string { return sandboxRef + v }

// DevSandboxImage is the locally built sandbox image used in dev mode.
const DevSandboxImage = "openfactory-sandbox:dev"
