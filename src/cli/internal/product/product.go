// Package product names the published OpenFactory artifacts.
//
// One release version tags everything: the CLI binary, the backend,
// cockpit, the agent and checks sandbox images, the quality analyzer image,
// and the release Compose file.
package product

const (
	// RepoSlug is the GitHub repository releases are published to.
	RepoSlug = "marianditt/openfactory"

	// Registry hosts the release images.
	Registry = "ghcr.io/marianditt"

	backendRef = Registry + "/openfactory-backend:"
	cockpitRef = Registry + "/openfactory-cockpit:"
	agentRef   = Registry + "/openfactory-agent:"
	gateRef    = Registry + "/openfactory-gate:"
	qualityRef = Registry + "/openfactory-quality:"
)

// BackendImage returns the backend image reference for a release version.
func BackendImage(v string) string { return backendRef + v }

// CockpitImage returns the cockpit image reference for a release version.
func CockpitImage(v string) string { return cockpitRef + v }

// AgentImage returns the agent sandbox image reference for a release version.
func AgentImage(v string) string { return agentRef + v }

// GateImage returns the checks (gate) sandbox image reference for a release version.
func GateImage(v string) string { return gateRef + v }

// QualityImage returns the quality analyzer image reference for a release version.
func QualityImage(v string) string { return qualityRef + v }

// DevQualityImage is the locally built quality analyzer image used in dev mode.
const DevQualityImage = "openfactory-quality:dev"

// DevAgentImage is the locally built agent sandbox image used in dev mode.
const DevAgentImage = "openfactory-agent:dev"

// DevGateImage is the locally built checks sandbox image used in dev mode.
const DevGateImage = "openfactory-gate:dev"
