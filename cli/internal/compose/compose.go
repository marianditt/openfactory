// Package compose runs docker compose against the generated stack.
package compose

import (
	"bytes"
	"os"
	"os/exec"

	"github.com/marianditt/openfactory/cli/internal/statedir"
)

// Stack is the Compose invocation for one resolved state directory.
type Stack struct {
	StateDir    string
	ProjectDir  string // where relative paths in the stack file resolve
	Dev         bool
	ComposeFile string
	EnvFile     string
}

// New builds the stack for a resolved state directory. In dev mode the
// project directory is the checkout (the copied stack file builds from it);
// in prod it is the state directory itself (all release paths are absolute).
func New(resolved statedir.Resolved) Stack {
	project := resolved.Dir
	if resolved.Dev {
		project = resolved.Checkout
	}
	return Stack{
		StateDir:    resolved.Dir,
		ProjectDir:  project,
		Dev:         resolved.Dev,
		ComposeFile: resolved.ComposeFile(),
		EnvFile:     resolved.EnvFile(),
	}
}

// base assembles the fixed argument prefix of every invocation.
func (s Stack) base() []string {
	args := []string{"compose", "-f", s.ComposeFile, "--project-directory", s.ProjectDir}
	if _, err := os.Stat(s.EnvFile); err == nil {
		// --env-file makes ${VAR} interpolations inside the stack resolve from
		// the generated secrets file; without it Compose only reads the
		// invoking shell, and a missing export would clobber a real key.
		args = append(args, "--env-file", s.EnvFile)
	}
	return args
}

// Env is the environment Compose interpolates from: the caller's plus the
// host state path. The dev stack file also interpolates ${PWD}; the release
// one interpolates ${OPENFACTORY_STATE_DIR} — both are pinned to the paths
// the daemon must see.
func (s Stack) Env() []string {
	env := os.Environ()
	env = append(env, "OPENFACTORY_STATE_DIR="+s.StateDir, "PWD="+s.ProjectDir)
	return env
}

// Run executes a compose command, streaming output to the terminal.
func (s Stack) Run(args ...string) error {
	command := exec.Command("docker", append(s.base(), args...)...)
	command.Env = s.Env()
	command.Stdout = os.Stdout
	command.Stderr = os.Stderr
	command.Stdin = os.Stdin
	if err := command.Start(); err != nil {
		return err
	}
	return command.Wait()
}

// Output executes a compose command and captures stdout.
func (s Stack) Output(args ...string) (string, error) {
	var stdout bytes.Buffer
	command := exec.Command("docker", append(s.base(), args...)...)
	command.Env = s.Env()
	command.Stdout = &stdout
	command.Stderr = nil
	err := command.Run()
	return stdout.String(), err
}

// ProjectName is the fixed Compose project of the factory.
const ProjectName = "openfactory"
