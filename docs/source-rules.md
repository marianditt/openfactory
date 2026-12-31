# Source rules

The quality gate runs OpenFactory's own source rules with Opengrep
([ADR 0039](adr/0039-factory-owned-quality-gate.md)). Write every rule yourself: do not copy
third-party rules.

## Layout

The rules are in `src/backend/analyzers/opengrep-rules/`, one YAML file per rule. The file is named
after the rule's ID: `python-<name>.yaml`, or `js-<name>.yaml` for JavaScript and TypeScript.

```yaml
rules:
  - id: python-dynamic-code
    languages: [python]
    severity: ERROR
    message: '`eval` and `exec` run text as code.'
    metadata:
      fix: Parse the data, or call a function chosen from a table.
    pattern: eval(...)
```

- `message` says in a sentence what is wrong. It is the finding's message.
- `metadata.fix` says in a sentence what to do instead. It is the finding's fix guidance. Do not use
  Opengrep's own `fix` key, which rewrites code.

Every match is a finding, with one exception: a rule with `metadata.max_depth` matches every control
block, and only a block enclosed by that many others is a finding. Such a rule may match the
keyword `try` or `switch` alone, where no code pattern stands for all forms of the block; the scanner
then finds where the block ends. `nosemgrep` markers and the project's ignore files have no effect.

## Fixtures

Each rule has one failing and one passing fixture in `src/backend/tests/quality_rules/<rule-id>/`:
`fail.<ext>.fixture` and `pass.<ext>.fixture`, where `<ext>` is the language's extension, such as
`py` or `ts`. The `.fixture` suffix keeps the checks and the quality gate from reading them as source.
The tests copy each one to a temporary folder under its real extension and scan it.

## Running the fixture tests

With `opengrep`, `lizard`, and `jscpd` on `PATH`:

```sh
cd src/backend
uv run pytest tests/test_quality_rules.py
```
