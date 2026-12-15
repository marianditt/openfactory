// Package ui prints the CLI's minimal, colored output.
package ui

import (
	"fmt"
	"os"
)

const (
	dim    = "\033[2m"
	green  = "\033[32m"
	yellow = "\033[33m"
	red    = "\033[31m"
	reset  = "\033[0m"
)

var useColor = isTTY()

func isTTY() bool {
	info, err := os.Stdout.Stat()
	return err == nil && info.Mode()&os.ModeCharDevice != 0
}

// Plain prints an unstyled line.
func Plain(format string, args ...any) { fmt.Printf(format+"\n", args...) }

// Step prints a dim progress line.
func Step(format string, args ...any) {
	fmt.Printf("%s%s%s\n", color(dim), fmt.Sprintf(format, args...), color(reset))
}

// OK prints a green success line.
func OK(format string, args ...any) {
	fmt.Printf("%s%s%s\n", color(green), fmt.Sprintf(format, args...), color(reset))
}

// Warn prints a yellow warning line.
func Warn(format string, args ...any) {
	fmt.Printf("%s%s%s\n", color(yellow), fmt.Sprintf(format, args...), color(reset))
}

// Fail prints a red error line to stderr and returns nothing; callers decide
// the exit code.
func Fail(format string, args ...any) {
	fmt.Fprintf(os.Stderr, "%s%s%s\n", color(red), fmt.Sprintf(format, args...), color(reset))
}

func color(code string) string {
	if !useColor {
		return ""
	}
	return code
}
