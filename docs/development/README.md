# Development

`npm ci` installs the tools. `npm run check` runs every gate:

| Gate | Command |
|---|---|
| Format and code rules | `npm run lint` (`npm run format` repairs) |
| Types | `npm run types` |
| Links, anchors, criteria and their tests | `npm run docs` |
| Tests | `npm test` |

`node apps/factory/cli.ts up` runs your own copy as the service. `npm start` runs it in the terminal.

`main` changes only through pull requests, and GitHub runs these gates on each one.
Every merge becomes a release. Commit titles [decide its number](../architecture/decisions/0003-release-every-merge.md),
so GitHub checks them too.

## Tests never use an AI

No test may spend a single token, whatever it proves. A complete run is tested with
[scripted agents](../../apps/factory/test/stand-ins/agent.ts) in place of the models, Docker and
GitHub. So the tests are free, repeatable and independent of accounts and usage limits. The factory and
GitHub also run them without any AI sign-in.

## Where things belong

| What | Where |
|---|---|
| What the product does | [Requirements](../../product/requirements/README.md) |
| What changes next | [Roadmap](../../product/roadmap.md) and its epics |
| Why the product is as it is | [Product decisions](../../product/decisions/README.md) |
| Why it is built this way | [Architecture](../architecture/README.md#decisions) |
| How to use it | [Manual](../manual/README.md) |

Every fact has one home; everything else links to it. Lessons become a check, a test, a decision or a
document.

## Criteria and tests

A criterion is a heading with its number in the requirements. Its test starts with the same number:
`test('AC-1 …')`.
