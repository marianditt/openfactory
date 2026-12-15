package cmds

import "github.com/marianditt/openfactory/cli/internal/ui"

// Down stops the factory stack.
func Down(flags Flags, volumes bool) error {
	resolved, err := Resolve(flags)
	if err != nil {
		return err
	}
	args := []string{"down", "--remove-orphans"}
	if volumes {
		args = append(args, "--volumes")
	}
	if err := runStack(resolved).Run(args...); err != nil {
		return err
	}
	ui.OK("OpenFactory is down")
	return nil
}
