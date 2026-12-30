package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"github.com/santhosh-tekuri/jsonschema/v6/kind"
	"golang.org/x/text/language"
	"golang.org/x/text/message"
)

const (
	// The one file the factory reads after the agent has ended its turn.
	messageFile = "message.json"
	accepted    = "Accepted. Your step is complete: end your turn now and write nothing more."
)

// messageTool describes a tool that hands one kind of message to the factory.
// The backend generates the schema from its message types, so that the format
// is defined once.
type messageTool struct {
	Name        string          `json:"name"`
	Description string          `json:"description"`
	Schema      json.RawMessage `json:"schema"`
}

// tool checks a message against its schema and leaves it in directory. A later
// message replaces an earlier one.
func (m messageTool) tool(directory string) (tool, error) {
	document, err := jsonschema.UnmarshalJSON(bytes.NewReader(m.Schema))
	if err != nil {
		return tool{}, fmt.Errorf("schema of %s: %w", m.Name, err)
	}
	compiler := jsonschema.NewCompiler()
	if err := compiler.AddResource(m.Name, document); err != nil {
		return tool{}, fmt.Errorf("schema of %s: %w", m.Name, err)
	}
	schema, err := compiler.Compile(m.Name)
	if err != nil {
		return tool{}, fmt.Errorf("schema of %s: %w", m.Name, err)
	}
	return tool{m.Name, m.Description, m.Schema, func(arguments json.RawMessage) (string, error) {
		content, err := jsonschema.UnmarshalJSON(bytes.NewReader(arguments))
		if err != nil {
			return "", fmt.Errorf("not accepted, the arguments are no JSON: %w", err)
		}
		if err := schema.Validate(content); err != nil {
			return "", refusal(err)
		}
		return accepted, m.store(directory, arguments)
	}}, nil
}

func (m messageTool) store(directory string, arguments json.RawMessage) error {
	body, err := json.Marshal(map[string]any{"tool": m.Name, "message": arguments})
	if err != nil {
		return err
	}
	// Replaced at once, so that the factory never reads half a message.
	draft := filepath.Join(directory, "."+messageFile)
	if err := os.WriteFile(draft, body, 0o600); err != nil {
		return err
	}
	return os.Rename(draft, filepath.Join(directory, messageFile))
}

// refusal names every field at fault, so that the agent can correct its call.
func refusal(err error) error {
	var invalid *jsonschema.ValidationError
	if !errors.As(err, &invalid) {
		return err
	}
	return fmt.Errorf("not accepted, correct these fields and call the tool again:\n- %s",
		strings.Join(faults(invalid), "\n- "))
}

func faults(invalid *jsonschema.ValidationError) []string {
	if len(invalid.Causes) > 0 {
		var found []string
		for _, cause := range invalid.Causes {
			found = append(found, faults(cause)...)
		}
		return slices.Compact(found)
	}
	at := place(invalid.InstanceLocation)
	switch reason := invalid.ErrorKind.(type) {
	case *kind.Required:
		return each(at, reason.Missing, "is missing")
	case *kind.AdditionalProperties:
		return each(at, reason.Properties, "is not a field of this message")
	case *kind.Pattern:
		return []string{at + ": must not be blank, and names, paths, and goals are one line"}
	}
	text := invalid.ErrorKind.LocalizedString(message.NewPrinter(language.English))
	if at == "" {
		return []string{text}
	}
	return []string{at + ": " + text}
}

func each(at string, fields []string, reason string) []string {
	var found []string
	for _, field := range fields {
		if at != "" {
			field = at + "." + field
		}
		found = append(found, field+": "+reason)
	}
	return found
}

// place is a path into the message, such as problems[0].file.
func place(location []string) string {
	var at strings.Builder
	for _, part := range location {
		switch {
		case strings.Trim(part, "0123456789") == "":
			at.WriteString("[" + part + "]")
		case at.Len() > 0:
			at.WriteString("." + part)
		default:
			at.WriteString(part)
		}
	}
	return at.String()
}
