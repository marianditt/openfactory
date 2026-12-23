"""The respond API: the boundary where decision interrupts take exact
choices only, while agent questions keep free text.
"""

from __future__ import annotations

from openfactory.automation.graph import PR_REVIEW_CHOICES
from openfactory.models import (
    InterruptKind,
    InterruptStatus,
    RunCreate,
)
from openfactory.store import Store


async def given_a_review_and_a_question(store: Store, run_id: str) -> tuple[str, str]:
    """A pending PR-review decision and a pending agent question, in order.

    Returns the two interrupt ids (review first, question second).
    """
    review = await store.create_interrupt(
        run_id,
        InterruptKind.PR_REVIEW,
        "Review pull request #9",
        body="Approve, reject, or leave open.",
        payload={
            "choices": list(PR_REVIEW_CHOICES),
            "destructive": ["Reject and close"],
        },
    )
    question = await store.create_interrupt(
        run_id,
        InterruptKind.AGENT_QUESTION,
        "The agent needs a clarification",
        body="Should the report write to stdout?",
        payload={},
    )
    return review.id, question.id


async def given_a_pending_clarify(store: Store, run_id: str) -> str:
    """A pending role-tagged clarify, as the implement workflow raises it."""
    clarify = await store.create_interrupt(
        run_id,
        InterruptKind.CLARIFY,
        "The orchestrator needs a clarification",
        body="Which agent should resolve the conflict?",
        payload={"kind": "clarify", "agent": "orchestrator", "return_to": "orchestrator"},
    )
    return clarify.id


async def test_a_decision_interrupt_refuses_free_text(
    api_stack, api_client
) -> None:
    """Decisions take exact choices only.

    Prose that used to be prefix-matched into a merge/close/fail is refused
    with 409 and leaves the interrupt pending. Agent questions keep free
    text, because the answer is consumed by the agent, never matched into an
    action.
    """
    store = api_stack.store
    run = await store.create_run(RunCreate(task="Add pagination"))
    review_id, question_id = await given_a_review_and_a_question(store, run.id)

    # when prose answers the decision
    refused = await api_client.post(
        f"/api/runs/{run.id}/interrupts/{review_id}/respond",
        json={"response": "lgtm, please merge it"},
    )

    # then it is refused with guidance, and the pending interrupt is left
    # untouched for a real choice.
    assert refused.status_code == 409
    assert "defined choices" in refused.json()["detail"]

    untouched = await store.get_interrupt(review_id)
    assert untouched is not None
    assert untouched.status is InterruptStatus.PENDING
    assert untouched.response is None

    # when the exact choice answers it instead
    accepted = await api_client.post(
        f"/api/runs/{run.id}/interrupts/{review_id}/respond",
        json={"response": "Leave open"},
    )

    # then it is recorded on the interrupt
    assert accepted.status_code == 200
    answered = await store.get_interrupt(review_id)
    assert answered is not None
    assert answered.response == "Leave open"

    # and agent questions keep free text
    free = await api_client.post(
        f"/api/runs/{run.id}/interrupts/{question_id}/respond",
        json={"response": "Yes — write it to stdout."},
    )
    assert free.status_code == 200


async def test_a_clarify_keeps_free_text(api_stack, api_client) -> None:
    """The role-tagged clarify is a question kind, not a decision.

    Its answer is consumed by the asking agent's own session — routed by
    the payload's `return_to` — so free text is the only honest response
    form, exactly like the planner's `agent_question`.
    """
    store = api_stack.store
    run = await store.create_run(RunCreate(task="Add pagination"))
    clarify_id = await given_a_pending_clarify(store, run.id)

    answered = await api_client.post(
        f"/api/runs/{run.id}/interrupts/{clarify_id}/respond",
        json={"response": "Target the demo module."},
    )

    assert answered.status_code == 200
    clarify = await store.get_interrupt(clarify_id)
    assert clarify is not None
    assert clarify.status is InterruptStatus.ANSWERED
    assert clarify.response == "Target the demo module."
