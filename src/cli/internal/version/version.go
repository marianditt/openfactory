// Package version carries the unified product release version.
//
// Release builds inject it with -ldflags
// "-X github.com/marianditt/openfactory/cli/internal/version.Version=vX.Y.Z";
// source builds report the dev placeholder.
package version

import "strings"

// Version is the OpenFactory release this CLI belongs to. One semver tags
// the CLI binary and the backend, cockpit, and sandbox images.
var Version = "0.0.0-dev"

// StripV removes the conventional leading "v" from a release version.
//
// The backend bakes the release tag — "v" included — into its image, while
// a source build carries no prefix; callers that print "v%s" use this to
// avoid rendering "vv1.2.14" for a release install.
func StripV(v string) string {
	return strings.TrimPrefix(strings.TrimPrefix(v, "v"), "V")
}
