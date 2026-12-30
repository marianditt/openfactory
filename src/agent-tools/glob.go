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
	for i := 0; i < len(glob); {
		source, length, err := globToken(glob, glob[i:])
		if err != nil {
			return "", err
		}
		out.WriteString(source)
		i += length
	}
	return out.String(), nil
}

// globToken translates the token that rest starts with, and returns how many
// bytes it spans. glob is the whole pattern, for error messages.
func globToken(glob, rest string) (string, int, error) {
	switch {
	case strings.HasPrefix(rest, "**/"):
		return "(?:[^/]+/)*", 3, nil
	case strings.HasPrefix(rest, "**"):
		return ".*", 2, nil
	case rest[0] == '*':
		return "[^/]*", 1, nil
	case rest[0] == '?':
		return "[^/]", 1, nil
	case rest[0] == '[':
		return classToken(glob, rest)
	case rest[0] == '{':
		return alternationToken(glob, rest)
	default:
		return regexp.QuoteMeta(rest[:1]), 1, nil
	}
}

func classToken(glob, rest string) (string, int, error) {
	end := strings.IndexByte(rest, ']')
	if end < 0 {
		return "", 0, fmt.Errorf("unterminated character class in %q", glob)
	}
	class := strings.ReplaceAll(rest[1:end], `\`, `\\`)
	if strings.HasPrefix(class, "!") {
		class = "^" + class[1:]
	}
	return "[" + class + "]", end + 1, nil
}

func alternationToken(glob, rest string) (string, int, error) {
	choices, length, err := alternation(rest)
	if err != nil {
		return "", 0, fmt.Errorf("%w in %q", err, glob)
	}
	sources := make([]string, len(choices))
	for n, choice := range choices {
		if sources[n], err = globSource(choice); err != nil {
			return "", 0, err
		}
	}
	return "(?:" + strings.Join(sources, "|") + ")", length, nil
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

const wildcards = "*?[{"

// expandBraces returns one glob per combination of the alternatives.
func expandBraces(glob string) ([]string, error) {
	start := strings.IndexByte(glob, '{')
	if start < 0 {
		if strings.Contains(glob, "}") {
			return nil, fmt.Errorf("a '}' without a '{' in %q", glob)
		}
		return []string{glob}, nil
	}
	choices, length, err := alternation(glob[start:])
	if err != nil {
		return nil, fmt.Errorf("%w in %q", err, glob)
	}
	if length == len("{}") {
		return nil, fmt.Errorf("an empty alternation in %q", glob)
	}
	var variants []string
	for _, choice := range choices {
		expanded, err := expandBraces(glob[:start] + choice + glob[start+length:])
		if err != nil {
			return nil, err
		}
		variants = append(variants, expanded...)
	}
	return variants, nil
}

// reachesUnder tells whether a brace-free glob can match a file below dir.
func reachesUnder(glob, dir string) bool {
	segments := strings.Split(glob, "/")
	for i, name := range strings.Split(dir, "/") {
		if i >= len(segments) {
			return false
		}
		if segments[i] == "**" {
			return true
		}
		if !segmentMatches(segments[i], name) {
			return false
		}
	}
	return len(segments) > strings.Count(dir, "/")+1
}

// overlap tells whether two brace-free globs, split into segments, can match
// the same path. When in doubt it says yes.
func overlap(one, two []string) bool {
	if startsDeep(one) {
		return overlap(one[1:], two) || len(two) > 0 && overlap(one, two[1:])
	}
	if startsDeep(two) {
		return overlap(two, one)
	}
	if len(one) == 0 || len(two) == 0 {
		return len(one) == len(two)
	}
	return segmentsMeet(one[0], two[0]) && overlap(one[1:], two[1:])
}

func startsDeep(segments []string) bool {
	return len(segments) > 0 && segments[0] == "**"
}

// segmentsMeet compares two wildcard segments by their literal start and end.
func segmentsMeet(one, two string) bool {
	switch wildOne, wildTwo := strings.ContainsAny(one, wildcards), strings.ContainsAny(two, wildcards); {
	case !wildOne && !wildTwo:
		return one == two
	case !wildTwo:
		return segmentMatches(one, two)
	case !wildOne:
		return segmentMatches(two, one)
	}
	headOne, headTwo := one[:strings.IndexAny(one, wildcards)], two[:strings.IndexAny(two, wildcards)]
	tailOne, tailTwo := one[strings.LastIndexAny(one, wildcards)+1:], two[strings.LastIndexAny(two, wildcards)+1:]
	return (strings.HasPrefix(headOne, headTwo) || strings.HasPrefix(headTwo, headOne)) &&
		(strings.HasSuffix(tailOne, tailTwo) || strings.HasSuffix(tailTwo, tailOne))
}

func segmentMatches(segment, name string) bool {
	matcher, err := compileGlob(segment)
	return err == nil && matcher.MatchString(name)
}
