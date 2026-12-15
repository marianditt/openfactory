// Package version carries the unified product release version.
//
// Release builds inject it with -ldflags
// "-X github.com/marianditt/openfactory/cli/internal/version.Version=vX.Y.Z";
// source builds report the dev placeholder.
package version

// Version is the OpenFactory release this CLI belongs to. One semver tags
// the CLI binary and the backend, cockpit, and sandbox images.
var Version = "0.0.0-dev"
