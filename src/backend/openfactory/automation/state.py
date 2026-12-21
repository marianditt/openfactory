"""LangGraph state for a run."""

from __future__ import annotations

from typing import TypedDict


class RunState(TypedDict, total=False):
    run_id: str
    task: str
    repo: str | None
    issue: str | None
    workspace: str
    repo_context: str | None
    # The same listing with every declared test path removed — the
    # implementer's view. The code and conflict rounds carry this one;
    # the full `repo_context` stays with the read-only roles that keep
    # the full view, and no declared test path ever reaches the
    # implementer's session through either.
    repo_context_blind: str | None
    # The tester's listing: the declared test paths alone, plus the
    # scaffold directories its globs are anchored under — no source, no
    # README, nothing else. The tester node carries this one; the
    # drafter's plan, never an implementation, is what its tests are
    # written against, so nothing outside the declared test paths ever
    # reaches the tester's session through it.
    repo_context_tests: str | None
    # The selected issue's full text, pulled by `prepare` with the
    # backend-owned token. When set, it — not the short task label — is the
    # agent prompt: selecting an issue is a dispatch entry point, and the
    # agent never has the GitHub access that pulled it.
    issue_text: str | None
    # The base the run's work is judged against: the commit `prepare` checked
    # out, refreshed by the gate whenever a rebase moves the run branch onto a
    # newer tip. Every later diff — the commit's, the API's — is computed from
    # the latest value.
    base_sha: str | None
    # Pending clarification: which role's session asked it, the question
    # itself, and the human's answer once given. An answer always returns to
    # the asking role's session — the same `send`, the same conversation —
    # so the checkpoint carries the routing across the pause.
    question: str | None
    answer: str | None
    question_agent: str | None
    # The drafter's validated implementation plan (goal, interfaces,
    # acceptance_criteria, steps, known_bugs, and optional guidance-only
    # pseudo_code), validated whole by the `draft` node. It rides the
    # checkpoint into the implementer's first-round prompt; the drafter's
    # own Q&A never crosses roles with it.
    implementation_plan: dict | None
    summary: str | None
    # Files the run changed, as of its latest commit. A gate rebase that
    # rewrites the run commit refreshes them against the moved base so the
    # recorded diff metadata never points at commits that no longer exist.
    changed_files: list[str]
    branch: str | None
    # The run's head commit. The post-commit rebase replaces it with the
    # rewritten sha, so a moved run never leaves a stale commit SHA in the
    # run's record.
    commit_sha: str | None
    pr_url: str | None
    pr_number: int | None
    pr_state: str | None
    merged_sha: str | None
    review_decision: str | None
    error: str | None
    # Persistent agent sessions, one per (run, agent): the handle for each
    # role the run opened, keyed by role, so a clarification answer returns
    # to the session that asked and no role ever continues another role's
    # conversation. `agent_handle` keeps the workflow owner's handle (the
    # implementer's in the code graph, the planner's in the plan graph) for
    # checkpoints written before the map existed. Never put secrets here —
    # the checkpointer stores this state.
    agent_handle: dict | None
    agent_handles: dict[str, dict]
    # A failing gate report waiting to be sent back into the session, and
    # which stage ("precommit" | "prepush") produced it.
    check_report: str | None
    check_stage: str | None
    # Failed checks/tests rounds since the run began or the human last chose
    # Continue. Reaching escalation_threshold asks the human; rebase conflicts
    # never touch this count. A reviewer rejection counts as a failed round
    # here too: it is the same loop of amend-and-retry, on the same counter.
    gate_failures: int
    # The reviewer's binary verdict on the run's diff, set by `agent_review`:
    # true publishes, false re-enters the relay. A question round never
    # touches it — asking is not a verdict.
    review_approved: bool
    # A rejection's structured feedback: one actionable section per relay
    # agent — `drafter`, `tester`, `implementer` — with the explicit word
    # "none" where an agent has nothing to address. It rides the checkpoint
    # while the rejection's relay is in flight and is spent when the relay
    # completes at `code`, so no round ever re-consumes stale feedback.
    review_feedback: dict | None
    # The statically selected relay agents a rejection still owes a round,
    # in relay order (drafter → tester → implementer). `agent_review` fills
    # it once from the feedback sections — an agent runs when its own or
    # any earlier section is actionable — and each relay node pops its own
    # head when its round completes, so the routers can only ever re-enter
    # the agents the rejection selected.
    relay_agents: list[str]
    # Set by the runner (with a `commit` checkpoint) when a run cancelled at
    # escalation is resumed for verification: the thread re-enters at `rebase`
    # and `gate_failures` keeps its count, so a failing gate escalates again
    # immediately instead of buying another fix round.
    resume_verify: bool
    # Plan workflow: the validated proposal the planner returned (goal_title,
    # plan, items) and the links the issue tracker returned after filing one
    # issue per item.
    plan_proposal: dict | None
    issue_links: list[dict] | None
    # The human's confirmation of the proposed plan (a PLAN choice).
    plan_decision: str | None
