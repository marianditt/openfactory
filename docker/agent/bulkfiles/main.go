// Command bulkfiles gives a coding agent one tool: move, copy, or delete many
// workspace files at once.
//
// It speaks the Model Context Protocol over stdin and stdout, so every agent
// harness can use the same binary. The working directory is the workspace. The
// scope file the factory generates for the role decides which paths the tool
// may touch; without it the tool refuses to start.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
)

const toolName = "bulk_files"

const description = "Move, copy, or delete many workspace files at once. " +
	"Selectors are workspace-relative globs (including **), regular expressions, or literal paths. " +
	"A destination ending in \"/\" keeps each file's name below it; {path}, {suffix}, {name}, {stem}, and {ext} " +
	"build a new path per file, which is also how to rename. " +
	"The whole batch is checked first and applied completely or not at all."

var inputSchema = json.RawMessage(`{
  "type": "object",
  "additionalProperties": false,
  "required": ["operation", "selectors"],
  "properties": {
    "operation": {"type": "string", "enum": ["move", "copy", "delete"]},
    "selectors": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
    "selector_kind": {"type": "string", "enum": ["glob", "regex", "literal"], "default": "glob"},
    "destination": {"type": "string", "minLength": 1}
  }
}`)

type request struct {
	ID     json.RawMessage `json:"id"`
	Method string          `json:"method"`
	Params json.RawMessage `json:"params"`
}

type rpcError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

type response struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      json.RawMessage `json:"id"`
	Result  any             `json:"result,omitempty"`
	Error   *rpcError       `json:"error,omitempty"`
}

func main() {
	if len(os.Args) != 2 {
		fmt.Fprintln(os.Stderr, "usage: bulkfiles <scope-file>")
		os.Exit(2)
	}
	if err := run(os.Args[1], os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "bulkfiles:", err)
		os.Exit(1)
	}
}

func run(scopeFile string, in io.Reader, out io.Writer) error {
	scope, err := loadScope(scopeFile)
	if err != nil {
		return err
	}
	root, err := os.OpenRoot(".")
	if err != nil {
		return err
	}
	defer func() { _ = root.Close() }()
	return serve(&workspace{root: root, scope: scope}, in, out)
}

// serve answers one request per line until the client closes the stream.
func serve(ws *workspace, in io.Reader, out io.Writer) error {
	reader := bufio.NewReader(in)
	encoder := json.NewEncoder(out)
	for {
		line, readErr := reader.ReadBytes('\n')
		if len(line) > 1 {
			if reply := handle(ws, line); reply != nil {
				if err := encoder.Encode(reply); err != nil {
					return err
				}
			}
		}
		if errors.Is(readErr, io.EOF) {
			return nil
		}
		if readErr != nil {
			return readErr
		}
	}
}

func handle(ws *workspace, line []byte) *response {
	var req request
	if err := json.Unmarshal(line, &req); err != nil {
		return &response{JSONRPC: "2.0", ID: json.RawMessage("null"), Error: &rpcError{-32700, "invalid JSON"}}
	}
	if req.ID == nil { // a notification expects no answer
		return nil
	}
	reply := &response{JSONRPC: "2.0", ID: req.ID}
	switch req.Method {
	case "initialize":
		var params struct {
			ProtocolVersion string `json:"protocolVersion"`
		}
		if err := json.Unmarshal(req.Params, &params); err != nil {
			reply.Error = &rpcError{-32602, "invalid parameters"}
			return reply
		}
		reply.Result = map[string]any{
			"protocolVersion": params.ProtocolVersion,
			"capabilities":    map[string]any{"tools": map[string]any{}},
			"serverInfo":      map[string]any{"name": "factory", "version": "1"},
		}
	case "ping":
		reply.Result = map[string]any{}
	case "tools/list":
		reply.Result = map[string]any{"tools": []any{map[string]any{
			"name": toolName, "description": description, "inputSchema": inputSchema,
		}}}
	case "tools/call":
		reply.Result, reply.Error = call(ws, req.Params)
	default:
		reply.Error = &rpcError{-32601, "method not found"}
	}
	return reply
}

// call runs the tool. A refused or failed batch is a tool result the model can
// read and act on, not a protocol error.
func call(ws *workspace, raw json.RawMessage) (any, *rpcError) {
	var params struct {
		Name      string `json:"name"`
		Arguments batch  `json:"arguments"`
	}
	if err := json.Unmarshal(raw, &params); err != nil {
		return nil, &rpcError{-32602, "invalid parameters"}
	}
	if params.Name != toolName {
		return nil, &rpcError{-32602, "unknown tool"}
	}
	text, failed := "", false
	if changes, err := ws.apply(params.Arguments); err != nil {
		text, failed = err.Error(), true
	} else {
		body, err := json.Marshal(map[string]any{"operation": params.Arguments.Operation, "changes": changes})
		if err != nil {
			return nil, &rpcError{-32603, err.Error()}
		}
		text = string(body)
	}
	return map[string]any{
		"content": []any{map[string]any{"type": "text", "text": text}},
		"isError": failed,
	}, nil
}
