"""Retired: the milestone grab-bag, divided by feature.

This module previously held every test from the first milestone in one
file. Each test now lives in the module that owns the feature it proves:

- test_sandbox.py — Docker command hardening, streamed output, cancellation
- test_tokens.py — the virtual-key broker and its scoping
- test_config.py — settings resolution: aliases, defaults, env precedence
- test_manifest.py — manifest roundtrips and upgrades
- test_stack.py — the Compose stack contract
- test_plugins.py — the plugin registry
- test_pr_review.py — the pull-request review flow
- test_interrupts_api.py — the respond API's choice-only boundary
- test_agent_models.py — per-agent model selection and its preflight
- test_model_connectors.py — connectors, catalogs, and model preflights
- test_runs_api.py — retry and resume-verification
- test_diagnostics_api.py — the system diagnostics endpoint
- test_testing_mode.py — the production/test-factory boundary

The file itself is empty of tests and should be deleted outright; it is
kept only as a pointer until that happens.
"""
