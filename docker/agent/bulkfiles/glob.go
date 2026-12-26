package main

import (
	"fmt"
	"regexp"
	"strings"
)

// compileGlob translates a workspace glob: `**` crosses directories, `*` and
// `?` stay inside one, `[...]` is a character class, and `{a,b}` alternates.
func compileGlob(glob string) (*regexp.Regexp, error) {
	source, err := globSource(glob)
	if err != nil {
		return nil, err
	}
	return regexp.Compile("^(?:" + source + ")$")
}

func globSource(glob string) (string, error) {
	var out strings.Builder
	for i := 0; i < len(glob); i++ {
		rest := glob[i:]
		switch {
		case strings.HasPrefix(rest, "**/"):
			out.WriteString("(?:[^/]+/)*")
			i += 2
		case strings.HasPrefix(rest, "**"):
			out.WriteString(".*")
			i++
		case rest[0] == '*':
			out.WriteString("[^/]*")
		case rest[0] == '?':
			out.WriteString("[^/]")
		case rest[0] == '[':
			end := strings.IndexByte(rest, ']')
			if end < 0 {
				return "", fmt.Errorf("unterminated character class in %q", glob)
			}
			class := strings.ReplaceAll(rest[1:end], `\`, `\\`)
			if strings.HasPrefix(class, "!") {
				class = "^" + class[1:]
			}
			out.WriteString("[" + class + "]")
			i += end
		case rest[0] == '{':
			choices, length, err := alternation(rest)
			if err != nil {
				return "", fmt.Errorf("%w in %q", err, glob)
			}
			sources := make([]string, len(choices))
			for n, choice := range choices {
				if sources[n], err = globSource(choice); err != nil {
					return "", err
				}
			}
			out.WriteString("(?:" + strings.Join(sources, "|") + ")")
			i += length - 1
		default:
			out.WriteString(regexp.QuoteMeta(rest[:1]))
		}
	}
	return out.String(), nil
}

// alternation splits the `{a,b}` that text starts with into its choices, and
// returns how many bytes it spans. Nested alternations stay in their choice.
func alternation(text string) ([]string, int, error) {
	var choices []string
	depth, start := 0, 1
	for i := range len(text) {
		switch text[i] {
		case '{':
			depth++
		case ',':
			if depth == 1 {
				choices = append(choices, text[start:i])
				start = i + 1
			}
		case '}':
			depth--
			if depth == 0 {
				return append(choices, text[start:i]), i + 1, nil
			}
		}
	}
	return nil, 0, fmt.Errorf("unterminated alternation")
}

// globPrefix is the directory a glob is anchored under: "src/a/*.go" → "src/a".
func globPrefix(glob string) string {
	if i := strings.IndexAny(glob, "*?[{"); i >= 0 {
		glob = glob[:i]
	}
	return glob[:max(strings.LastIndexByte(glob, '/'), 0)]
}
