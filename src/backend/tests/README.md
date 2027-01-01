# Backend tests

Everything a test needs is in this folder: you can change any test without knowing the source code.

## Where things are

| For tests of | Use |
| --- | --- |
| the HTTP API | the fixtures `api_client` and `api_stack` (`conftest.py`) |
| a run through its steps | `run_helpers` and the helpers beside it (`support.py`) |
| several runs that take turns | `factory` (`scheduling_support.py`) |
| computing time | the `clock` fixture (`conftest.py`) |
| the limits: complexity, length, parameters, duplication | `limit_findings_in` (`analyzer_scans.py`) |
| a source rule | the table in `test_quality_rules.py` and the samples in `quality_rules/` |

## Writing a test

- **The name says what must be true**, as a sentence: `test_six_parameters_are_a_finding`.
- **Three parts with a blank line between them:** the situation, the one action, what must be true.
- **Check what a user or another part of the system can see**, through the API or a public function.
  Never import or patch a name that starts with `_`.
- **Check exact values.** `== 42` finds errors that `> 0` lets through.
- **"Nothing was found" needs a proof that something was looked at.** Otherwise the test also
  passes when the code never ran.
- **Never wait for a fixed time.** Move the `clock`, or wait for a condition with `eventually` or
  `reaches`.
- **Every test works alone and in any order.** Only results that no test can change are shared.

## Tests that run the real analyzers

An analyzer takes seconds to start, so how a test scans decides how long the suite takes.

- **A limit:** `limit_findings_in({"app.py": code})`, one second.
- **A source rule:** a `Sample` as the test's parameter, and the `findings_of` fixture. All samples are
  scanned together, so one more costs next to nothing.
- **Limits and rules together, or several files for the rules:** `findings_in({...})`, eight seconds. Only
  when the cheaper ways cannot show it.

### Adding a source rule

1. Add `quality_rules/<rule>/fail.<ext>.fixture` with every variant the rule must report.
2. Add `quality_rules/<rule>/pass.<ext>.fixture` with the accepted ways to do the same.
3. Add the rule to `PYTHON`, `JAVASCRIPT`, or `TYPESCRIPT_ONLY` in `test_quality_rules.py`, with a text
   from each offending line.

JavaScript rules need the samples as `js` and as `ts`. They are scanned as `jsx` and `tsx` too.
