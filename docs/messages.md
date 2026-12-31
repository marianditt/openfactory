# Messages

Agents, the factory, and you pass everything to each other as messages: one JSON object in one file.
There are six types ([ADR 0047](adr/0047-six-message-types.md)). `openfactory/messages.py` defines and
checks them, and the tests read every example on this page.

Agents hand their messages in [through tools](agents.md#handing-in-a-message). The files are in the
folder of the step that wrote them, such as `0003-orchestrator/out/task.json`.

## Rules

- **Every field is always there.** Without a value it is `null` or `[]`. An unknown field is refused.
- **Text is a list of lines**, because agents read files by lines. A writer may give one string: it is
  split at its line breaks, and after 1500 characters. Names, paths, goals, and titles are one line.
- **An error names its field**, such as `problems[0].file: is missing`.

Every message starts with the same four fields, which the factory writes:

| Field | Meaning |
| --- | --- |
| `type` | `task`, `question`, `answer`, `result`, `plan`, or `commit` |
| `step` | the step that wrote it; `0` is the order that starts the run |
| `from` | `human`, `factory`, or the agent |
| `time` | when, with its time zone |

There is no receiver: most messages have several readers. Only a `task` names one.

## `task`: what somebody has to do

From you, or from the orchestrator to the tester or the implementer.

| Field | Meaning |
| --- | --- |
| `to` | `tester` or `implementer`; `null` in your own task |
| `goal`, `context` | what to reach, and what helps to understand it |
| `requirements` | what has to be true in the end; at least one from the orchestrator |
| `interfaces` | what the tests use and the source provides: `name`, `location` (the exact import), `signature`, and what it `needs` around it |
| `problems` | the `quality`, `code`, and `conflict` [problems](#problems) to fix. The orchestrator names their ids, and the factory copies them unchanged from the result that found them, only for files the receiver may see |
| `answers` | the step whose question this task answers, or `null` |

```json
{
  "type": "task", "step": 0, "from": "human", "time": "2026-12-30T17:00:00Z",
  "to": null,
  "goal": "Agent cards show the active model",
  "context": ["I want to see on each card which model is used right now."],
  "requirements": [], "interfaces": [], "problems": [], "answers": null
}
```

```json
{
  "type": "task", "step": 6, "from": "orchestrator", "time": "2026-12-30T17:09:00Z",
  "to": "tester",
  "goal": "Prove that agent cards show the active model",
  "context": [],
  "requirements": [["Shows the first available model"], ["Shows 'No model' when none is available"]],
  "interfaces": [{
    "name": "AgentCard",
    "location": "import { AgentCard } from \"src/pages/AgentsPage\"",
    "signature": ["function AgentCard(props: { agent: Agent }): JSX.Element", "interface Agent { name: string; models: string[] }"],
    "needs": ["A QueryClientProvider around it"]
  }],
  "problems": [],
  "answers": 5
}
```

## `question`: what somebody needs to know or have decided

| Field | Meaning |
| --- | --- |
| `topic` | what it is about: `clarification`, `limit_reached`, `violation`, `unavailable`, `account`, `plan`, or `pull_request` |
| `text`, `reason` | the question, and why it is asked |
| `options` | the answers to choose from, each with its `effect`; `[]` for free text only |
| `recommendation` | the option the asker would choose, or `null` |
| `retry_at` | when it can go on by itself, or `null` |

```json
{
  "type": "question", "step": 3, "from": "orchestrator", "time": "2026-12-30T17:04:00Z",
  "topic": "clarification",
  "text": ["Should a paused model count as available?"],
  "reason": ["The task does not say, and it changes what the card shows."],
  "options": [
    {"choice": "Yes", "effect": "The card shows the paused model"},
    {"choice": "No", "effect": "The card shows the next model"}
  ],
  "recommendation": "No",
  "retry_at": null
}
```

## `answer`: what you decided, said, or both

| Field | Meaning |
| --- | --- |
| `question_step` | the step that asked |
| `choice`, `text` | the chosen option, and what you add in your own words; at least one of them |
| `accepted_problems` | quality problems you let pass: `id`, `reason`, and `expires_on` or `null` |

`@tester` in the `text` says whom it is for, as do the names of the other agents of the workflow:
`@orchestrator`, `@implementer`, `@implementation_reviewer`, `@planner`, and `@plan_reviewer`. Such an
agent gets the answer in its next step. The tester and the implementer get it through the
orchestrator's next task, and nothing is committed or published before that. An unknown name is only
text. On GitHub an agent's name is posted as code, so that it notifies nobody.

```json
{
  "type": "answer", "step": 18, "from": "human", "time": "2026-12-30T18:20:00Z",
  "question_step": 17,
  "choice": "Continue",
  "text": ["Split it when the page grows."],
  "accepted_problems": [{"id": "9.1", "reason": ["Will be split later"], "expires_on": "2027-03-31"}]
}
```

## `result`: how a step ended

| Field | Meaning |
| --- | --- |
| `status` | `ok`: done. `failed`: an agent has to fix the work. `unavailable`: the factory could not do it. `skipped`: there was nothing to do |
| `summary` | what happened |
| `problems` | [problems](#problems) that were found, also beside `ok`, such as a defect an agent suspects |
| `changes` | the files that changed: `path`, and `added`, `modified`, or `deleted` |
| `commands` | the commands that ran |
| `references` | what was made or used in Git and on GitHub: `base`, `branch`, `commit`, `pull_request`, or `issue`. A pull request has the `state` `open`, `merged`, or `closed` |

A command succeeded only with `exit_code` 0. Without an exit code it was stopped, or it never ran when
`seconds` is missing, too. `output_file` has its complete output. `results_file` has every test's
result, message, and traceback as JUnit; the `result` does not repeat them. A failed `result` has at
least one problem or failed command.

```json
{
  "type": "result", "step": 10, "from": "factory", "time": "2026-12-30T17:40:00Z",
  "status": "failed",
  "summary": ["1 of 212 tests failed"],
  "problems": [],
  "changes": [],
  "commands": [{
    "name": "test", "command": "vitest run", "exit_code": 1, "seconds": 41.0,
    "output_file": "01-test.log", "results_file": "01-test.xml",
    "tests": {"total": 212, "failed": 1, "skipped": 0}
  }],
  "references": []
}
```

```json
{
  "type": "result", "step": 12, "from": "factory", "time": "2026-12-30T18:00:00Z",
  "status": "ok",
  "summary": ["Opened pull request 80"],
  "problems": [],
  "changes": [{"path": "src/pages/AgentsPage.tsx", "change": "modified"}],
  "commands": [],
  "references": [
    {"kind": "commit", "value": "9c1d2e3", "url": null, "state": null},
    {"kind": "pull_request", "value": "80", "url": "https://github.com/owner/name/pull/80", "state": "open"}
  ]
}
```

## `plan`: how the planner splits a goal

`outline` is the short overview that every filed issue shows. Each of the `tasks` becomes one issue,
with at least one requirement. `depends_on` names the goals of the tasks that come first.

```json
{
  "type": "plan", "step": 4, "from": "planner", "time": "2026-12-30T17:20:00Z",
  "goal": "Show test statistics",
  "outline": ["1. Store the results of each run.", "2. Show them over time."],
  "tasks": [
    {
      "goal": "Store test results per run",
      "context": ["The JUnit files already exist."],
      "requirements": [["Each run keeps total, failed, and skipped"]],
      "depends_on": []
    },
    {
      "goal": "Show results over time",
      "context": [],
      "requirements": [["A chart shows the last 30 runs"]],
      "depends_on": ["Store test results per run"]
    }
  ]
}
```

## `commit`: how finished work is committed and proposed

`message` is the commit message, `title` and `description` are the pull request's, and `version` is
`patch`, `minor`, or `major`.

```json
{
  "type": "commit", "step": 9, "from": "orchestrator", "time": "2026-12-30T17:30:00Z",
  "message": ["feat: show the active model on agent cards"],
  "version": "minor",
  "title": "Show the active model on agent cards",
  "description": ["Each card names the model in use."]
}
```

## Problems

A problem has a `kind` with its own fields, and an `id` such as `12.3`: the third problem of step 12.

| Kind | Meaning | Fields |
| --- | --- | --- |
| `quality` | the quality gate found something | `rule`, `message` (what is wrong, in a sentence), `file`, `line`, `source`, `fix`, and the `fingerprint` that recognizes the same code later |
| `code` | a linter or a compiler found something | `check` (the command that found it), `rule` or `null`, `file`, `line`, and the `message` as it was printed |
| `conflict` | a file cannot be merged with the base | `file`, `message` |
| `remark` | an agent objects, or suspects a defect | `for` (who has to act), `file`, `line`, `problem`, `expected` |
| `violation` | an agent broke a rule | `rule` (`outside_view`, `invalid_result`, or `commit_during_conflict`), `file`, `message` |

Results of earlier runs have `metric`, `measured` and `limit` in a `quality` problem instead of `rule`
and `message`. They are still read, as the new fields.

Failed commands and tests are no problems of their own: `commands` has them already. What a failed check
printed without a place in the code is only in its `output_file`. Warnings count when there are no errors.

```json
{
  "type": "result", "step": 12, "from": "factory", "time": "2026-12-30T17:50:00Z",
  "status": "failed",
  "summary": ["One example of each kind; a real result has only its own"],
  "problems": [
    {
      "kind": "quality", "id": "12.1", "rule": "complexity",
      "message": "Complexity is 14, the limit is 10.",
      "file": "src/pages/AgentsPage.tsx", "line": 40,
      "source": ["export function AgentCard(props) {", "}"],
      "fix": ["Split the function"], "fingerprint": "a81f"
    },
    {
      "kind": "code", "id": "12.5", "check": "app-eslint", "rule": "no-undef", "file": "src/pages/AgentsPage.tsx",
      "line": 12, "message": ["error  'model' is not defined  no-undef"]
    },
    {"kind": "conflict", "id": "12.2", "file": "src/pages/AgentsPage.tsx", "message": ["Changed on both sides"]},
    {
      "kind": "remark", "id": "12.3", "for": "implementer", "file": "src/pages/AgentsPage.tsx", "line": 48,
      "problem": ["Paused models are still shown"], "expected": ["Paused models are skipped"]
    },
    {
      "kind": "violation", "id": "12.4", "rule": "outside_view", "file": "src/pages/helpers.ts",
      "message": ["The tester may only change test files"]
    }
  ],
  "changes": [], "commands": [], "references": []
}
```

## Activity: what happened while a step ran

Beside its messages, each step has an `activity.jsonl`, with one JSON object per line
([ADR 0052](adr/0052-activity-is-a-file-of-its-step.md)). It is for you: nobody reads it as a result. A
field without a value is left out.

| Field | Meaning |
| --- | --- |
| `time`, `kind` | when, and what it is |
| `text` | what was thought, said, done, or answered, complete |
| `attempt` | the attempt of the agent; `step.json` says on which model |
| `call`, `tool`, `input` | a tool call; its result has the same `call` |
| `failed` | `true` when a tool refused or failed |

| Who | Kinds |
| --- | --- |
| An agent | `thought`, `message`, `tool_call`, `tool_result`, `usage` |
| The factory | `action`; `output` is what an agent's program printed as an error |
| You | `asked`, `answered`: when the step waited for you, not what was said |
| Both | `error` |

What a check printed is not activity: it is the `output_file` of its command.

```jsonl
{"time":"2026-12-30T17:12:04Z","kind":"thought","text":"I should look at the card first.","attempt":1}
{"time":"2026-12-30T17:12:05Z","kind":"tool_call","attempt":1,"call":"c1","tool":"read","input":{"filePath":"src/pages/AgentsPage.tsx"}}
{"time":"2026-12-30T17:12:05Z","kind":"tool_result","text":"export function AgentsPage() {","attempt":1,"call":"c1"}
```
