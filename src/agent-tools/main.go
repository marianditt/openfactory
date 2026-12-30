// Command factory-tools gives a coding agent the factory tools of its role:
//
//   - bulk_files moves, copies, or deletes many workspace files at once, within
//     the paths the role may change.
//   - set_test_globs changes which files of an app are its tests.
//   - send_result, ask, and the like hand the outcome of a step to the factory.
//
// The one argument is a file the factory writes for each step. It names the
// tools; without it the program refuses to start.
//
// It speaks the Model Context Protocol over stdin and stdout, so every agent
// harness can use the same binary. The working directory is the workspace.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
)

// tool is what the server offers. A call returns what the model reads; its
// error is a refusal the model can act on.
type tool struct {
	name, description string
	inputSchema       json.RawMessage
	call              func(arguments json.RawMessage) (string, error)
}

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
	if err := run(os.Args[1:], os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "factory-tools:", err)
		os.Exit(1)
	}
}

// config is what the factory lets one role do with these tools.
type config struct {
	BulkFiles    *scopeGlobs   `json:"bulk_files"`
	SetTestGlobs bool          `json:"set_test_globs"`
	Messages     []messageTool `json:"messages"`
	// Where an accepted message is left for the factory.
	Out string `json:"out"`
}

func run(args []string, in io.Reader, out io.Writer) error {
	if len(args) != 1 {
		return errors.New("usage: factory-tools <config-file>")
	}
	body, err := os.ReadFile(args[0])
	if err != nil {
		return err
	}
	var settings config
	if err := json.Unmarshal(body, &settings); err != nil {
		return fmt.Errorf("config file: %w", err)
	}
	root, err := os.OpenRoot(".")
	if err != nil {
		return err
	}
	defer func() { _ = root.Close() }()
	offered, err := settings.tools(root)
	if err != nil {
		return err
	}
	return serve(offered, in, out)
}

func (c config) tools(root *os.Root) ([]tool, error) {
	var offered []tool
	if c.BulkFiles != nil {
		scope, err := c.BulkFiles.compile()
		if err != nil {
			return nil, err
		}
		offered = append(offered, bulkTool(&workspace{root: root, scope: scope}))
	}
	if c.SetTestGlobs {
		offered = append(offered, layoutTool(root))
	}
	for _, described := range c.Messages {
		sender, err := described.tool(c.Out)
		if err != nil {
			return nil, err
		}
		offered = append(offered, sender)
	}
	return offered, nil
}

// serve answers one request per line until the client closes the stream.
func serve(offered []tool, in io.Reader, out io.Writer) error {
	reader := bufio.NewReader(in)
	encoder := json.NewEncoder(out)
	for {
		line, readErr := reader.ReadBytes('\n')
		if len(line) > 1 {
			if reply := handle(offered, line); reply != nil {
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

func handle(offered []tool, line []byte) *response {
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
		listed := []any{}
		for _, one := range offered {
			listed = append(listed, map[string]any{
				"name": one.name, "description": one.description, "inputSchema": one.inputSchema,
			})
		}
		reply.Result = map[string]any{"tools": listed}
	case "tools/call":
		reply.Result, reply.Error = call(offered, req.Params)
	default:
		reply.Error = &rpcError{-32601, "method not found"}
	}
	return reply
}

// call runs the tool. A refusal is a tool result the model can read and act on,
// not a protocol error.
func call(offered []tool, raw json.RawMessage) (any, *rpcError) {
	var params struct {
		Name      string          `json:"name"`
		Arguments json.RawMessage `json:"arguments"`
	}
	if err := json.Unmarshal(raw, &params); err != nil {
		return nil, &rpcError{-32602, "invalid parameters"}
	}
	index := slices.IndexFunc(offered, func(one tool) bool { return one.name == params.Name })
	if index < 0 {
		return nil, &rpcError{-32602, "unknown tool"}
	}
	text, err := offered[index].call(params.Arguments)
	if err != nil {
		text = err.Error()
	}
	return map[string]any{
		"content": []any{map[string]any{"type": "text", "text": text}},
		"isError": err != nil,
	}, nil
}
