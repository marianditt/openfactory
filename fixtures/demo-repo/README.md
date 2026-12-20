# Demo Repository

A tiny Python project used as the target for OpenFactory's local walking
skeleton. The agent is expected to add modules and tests here; OpenFactory
commits the result and shows the diff in the cockpit.

## Layout

```
src/demo/        package modules
tests/           pytest tests
```

The root `openfactory.yaml` declares this layout for OpenFactory: the
`apps:` registry maps `src/demo` as the app's source and `tests/**` as its
test files. See the comments in that file for the schema.

## Run tests

```bash
python -m pytest
```
