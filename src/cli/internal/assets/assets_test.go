package assets

import (
	"strings"
	"testing"
)

// The one stack template serves dev and release; these tests pin the
// contract both renderings must keep for the backend to boot, proxy, and
// upgrade: the version pins, the split networks, the state mounts, and the
// secret handling.
func TestReleaseComposePinsTheVersion(t *testing.T) {
	out := ReleaseCompose("v9.9.9")

	if strings.Contains(out, VersionPlaceholder) {
		t.Fatal("release compose still carries an unsubstituted version placeholder")
	}
	for _, marker := range []string{"# __BACKEND_SOURCE__", "# __COCKPIT_SOURCE__", "# __SELF_IMAGE__"} {
		if strings.Contains(out, marker) {
			t.Fatalf("release compose still carries the renderer marker %q", marker)
		}
	}
	for _, ref := range []string{
		"image: ghcr.io/marianditt/openfactory-backend:v9.9.9",
		"image: ghcr.io/marianditt/openfactory-cockpit:v9.9.9",
		"OPENFACTORY_SELF_IMAGE: ghcr.io/marianditt/openfactory-backend:v9.9.9",
	} {
		if !strings.Contains(out, ref) {
			t.Errorf("release compose is missing %q", ref)
		}
	}
	if strings.Contains(out, "build:") {
		t.Error("release compose must never build from a context; it pulls pinned images")
	}
}

func TestDevComposeBuildsFromTheCheckout(t *testing.T) {
	out := DevCompose("v9.9.9")

	for _, ref := range []string{
		"build: ${OPENFACTORY_BACKEND_CONTEXT:-./src/backend}",
		"image: ${OPENFACTORY_BACKEND_IMAGE:-openfactory-backend:dev}",
		"build: ${OPENFACTORY_COCKPIT_CONTEXT:-./src/frontend}",
		"image: ${OPENFACTORY_COCKPIT_IMAGE:-openfactory-cockpit:dev}",
	} {
		if !strings.Contains(out, ref) {
			t.Errorf("dev compose is missing %q", ref)
		}
	}
	if strings.Contains(out, "OPENFACTORY_SELF_IMAGE") {
		t.Error("dev compose must not claim a release self-image: upgrades are refused in dev")
	}
	if strings.Contains(out, VersionPlaceholder) {
		t.Fatal("dev compose still carries an unsubstituted version placeholder")
	}
}

func TestBothStacksKeepTheNetworkContract(t *testing.T) {
	for name, out := range map[string]string{
		"release": ReleaseCompose("v9.9.9"),
		"dev":     DevCompose("v9.9.9"),
	} {
		if !strings.Contains(out, "OPENFACTORY_AGENT_PROXY_URL: http://backend:3128") {
			t.Errorf("%s compose lost the agents' only way out", name)
		}
		if !strings.Contains(out, "internal: true") {
			t.Errorf("%s compose lost the internal agent network", name)
		}
		if !strings.Contains(out, "name: openfactory-gate") {
			t.Errorf("%s compose lost the egress-enabled checks network", name)
		}
		if !strings.Contains(out, "${OPENFACTORY_STATE_DIR}:/state") {
			t.Errorf("%s compose lost the read-write state mount the cockpit writes secrets through", name)
		}
		if strings.Contains(out, "${PWD}") {
			t.Errorf("%s compose depends on where it is applied from; a shell resets PWD", name)
		}
		if !strings.Contains(out, "${OPENFACTORY_STATE_DIR}/.env") {
			t.Errorf("%s compose lost the generated env_file", name)
		}
		if strings.Contains(out, "OPENFACTORY_GITHUB_TOKEN:") {
			t.Errorf("%s compose re-declares the GitHub token in its environment block", name)
		}
	}
}
