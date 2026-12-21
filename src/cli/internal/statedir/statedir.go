// Package statedir resolves where the factory's generated state lives.
//
// The rule is one, in order:
//
//  1. an explicit --state-dir argument or OPENFACTORY_STATE_DIR variable;
//  2. dev mode — the working directory is inside an OpenFactory source
//     checkout (or --dev was passed) — uses <checkout>/.openfactory;
//  3. otherwise the XDG data home: ${XDG_DATA_HOME:-~/.local/share}/openfactory.
//
// A legacy ~/.openfactory with a manifest inside is adopted when the XDG
// directory has not been initialized, so old installs keep working.
package statedir

import (
	"errors"
	"os"
	"path/filepath"
)

// StateDirName is the directory name of the state root inside a checkout.
const StateDirName = ".openfactory"

// ManifestName is the file that marks an initialized state directory.
const ManifestName = "openfactory.yaml"

// Resolved is the state directory the command operates on.
type Resolved struct {
	// Dir is the absolute state directory.
	Dir string
	// Dev is true when the state belongs to a source checkout.
	Dev bool
	// Checkout is the absolute repository root when Dev is true.
	Checkout string
}

// ErrNoCheckout is returned when dev mode is forced outside a checkout.
var ErrNoCheckout = errors.New(
	"--dev requires an OpenFactory source checkout (compose.yaml + src/backend/pyproject.toml)",
)

// IsCheckout reports whether dir looks like an OpenFactory source checkout.
func IsCheckout(dir string) bool {
	if dir == "" {
		return false
	}
	compose, err1 := os.Stat(filepath.Join(dir, "compose.yaml"))
	backend, err2 := os.Stat(filepath.Join(dir, "src", "backend", "pyproject.toml"))
	return err1 == nil && err2 == nil && !compose.IsDir() && !backend.IsDir()
}

// FindCheckout walks up from dir to the nearest OpenFactory checkout.
func FindCheckout(dir string) string {
	for {
		if IsCheckout(dir) {
			return dir
		}
		parent := filepath.Dir(dir)
		if parent == dir {
			return ""
		}
		dir = parent
	}
}

func abs(dir string) string {
	if resolved, err := filepath.Abs(dir); err == nil {
		return resolved
	}
	return dir
}

func explicit(dir string, forceDev bool) (Resolved, error) {
	resolved := Resolved{Dir: abs(dir), Dev: forceDev || IsCheckout(dir)}
	if resolved.Dev {
		resolved.Checkout = FindCheckout(resolved.Dir)
		if resolved.Checkout == "" {
			// An explicit state dir inside a checkout still resolves the
			// checkout from the working directory.
			if found := FindCheckout(workingDir()); found != "" {
				resolved.Checkout = found
			}
		}
	}
	return resolved, nil
}

func workingDir() string {
	dir, err := os.Getwd()
	if err != nil {
		return "."
	}
	return dir
}

// prodDir is the default (non-checkout) state directory.
func prodDir() string {
	if base := os.Getenv("XDG_DATA_HOME"); base != "" {
		return filepath.Join(base, "openfactory")
	}
	home, err := os.UserHomeDir()
	if err != nil {
		return filepath.Join(".local", "share", "openfactory")
	}
	return filepath.Join(home, ".local", "share", "openfactory")
}

// legacyDir adopts a pre-XDG state directory when it was initialized and the
// default was not, so existing installs are not silently forked.
func legacyDir() string {
	home, err := os.UserHomeDir()
	if err != nil {
		return ""
	}
	candidate := filepath.Join(home, StateDirName)
	if manifestExists(candidate) && !manifestExists(prodDir()) {
		return candidate
	}
	return ""
}

func manifestExists(dir string) bool {
	info, err := os.Stat(filepath.Join(dir, ManifestName))
	return err == nil && !info.IsDir()
}

// Resolve applies the single state-directory rule.
func Resolve(explicitDir string, forceDev bool) (Resolved, error) {
	if explicitDir != "" {
		return explicit(explicitDir, forceDev)
	}
	if fromEnv := os.Getenv("OPENFACTORY_STATE_DIR"); fromEnv != "" {
		return explicit(fromEnv, forceDev)
	}
	if checkout := FindCheckout(workingDir()); checkout != "" {
		return Resolved{Dir: filepath.Join(checkout, StateDirName), Dev: true, Checkout: checkout}, nil
	}
	if forceDev {
		return Resolved{}, ErrNoCheckout
	}
	if legacy := legacyDir(); legacy != "" {
		return Resolved{Dir: legacy}, nil
	}
	return Resolved{Dir: prodDir()}, nil
}

// ComposeFileName, EnvFileName, GatewayConfigPath mirror the backend's
// canonical layout inside the state directory.
const (
	ComposeFileName = "compose.yaml"
	EnvFileName     = ".env"
)

// ComposeFile is the generated stack definition inside the state directory.
func (r Resolved) ComposeFile() string { return filepath.Join(r.Dir, ComposeFileName) }

// EnvFile is the generated environment file inside the state directory.
func (r Resolved) EnvFile() string { return filepath.Join(r.Dir, EnvFileName) }
