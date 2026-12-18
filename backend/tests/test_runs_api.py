"""The runs API: retrying a failed run, and resuming the checks-only
verification of a run the user cancelled at the escalation decision.
"""

from __future__ import annotations

from openfactory.models import (
    InterruptKind,
    Run,
    RunCreate,
    RunStatus,
    RunWorkflow,
)
from openfactory.store import Store


async def given_a_failed_run(store: Store) -> Run:
    """A plan run that failed on a repo and issue the user cares about."""
    run = await store.create_run(
        RunCreate(
            task="Fix the name input",
            repo="owner/repo",
            issue="42",
            workflow=RunWorkflow.PLAN,
        )
    )
    await store.finish_run(run.id, RunStatus.FAILED, error="boom")
    return run


async def test_a_retry_creates_a_fresh_run_from_a_failed_one(api_stack, api_client) -> None:
    store = api_stack.store
    worker = api_stack.worker

    # given a failed run carrying the user's task, repo, issue, and workflow
    source = await given_a_failed_run(store)

    # when it is retried
    response = await api_client.post(f"/api/runs/{source.id}/retry")

    # then a fresh queued run carries the same dispatch, and the worker woke
    assert response.status_code == 201
    retry = response.json()
    assert retry["id"] != source.id
    assert retry["status"] == RunStatus.QUEUED.value
    assert retry["task"] == source.task
    assert retry["repo"] == source.repo
    assert retry["issue"] == source.issue
    assert retry["workflow"] == RunWorkflow.PLAN.value

    # and the source run is left untouched
    original = await store.get_run(source.id)
    assert original is not None
    assert original.status is RunStatus.FAILED

    # and the fresh run records where it came from
    events = await store.list_events(retry["id"])
    assert events[0].type == "run.created"
    assert events[0].data["retried_from"] == source.id
    diagnostics = await store.list_system_events(kind="run.retried")
    assert diagnostics[0].data == {
        "source_run_id": source.id,
        "source_status": RunStatus.FAILED.value,
    }

    # while an active run cannot be retried again, and an unknown id is 404
    refused = await api_client.post(f"/api/runs/{retry['id']}/retry")
    assert refused.status_code == 409
    missing = await api_client.post("/api/runs/run_unknown/retry")
    assert missing.status_code == 404

    assert worker.woke is True


async def given_a_run_cancelled_at_escalation(store: Store) -> Run:
    """A run the user cancelled at the escalation decision: the gate decision
    was answered with Cancel, the worker carried that into the graph, and the
    runner marked the run cancelled."""
    escalation = await store.create_run(
        RunCreate(task="Fix the lint", repo="owner/repo", workflow=RunWorkflow.IMPLEMENT)
    )
    interrupt = await store.create_interrupt(
        escalation.id,
        InterruptKind.GRAPH_DECISION,
        "QA gate keeps failing",
        body="The agent did not make the checks gate pass 1 time(s).",
        payload={"kind": "graph_decision", "choices": ["Continue", "Cancel"]},
    )
    await store.answer_interrupt(escalation.id, interrupt.id, "Cancel")
    claimed = await store.claim_next()
    assert claimed is not None and claimed.id == escalation.id
    await store.finish_run(escalation.id, RunStatus.CANCELLED, error="cancelled by user")
    return escalation


async def given_a_run_cancelled_elsewhere(store: Store) -> Run:
    """A run the user cancelled without ever reaching escalation."""
    elsewhere = await store.create_run(RunCreate(task="Something else"))
    await store.update_run(elsewhere.id, status=RunStatus.RUNNING)
    await store.finish_run(elsewhere.id, RunStatus.CANCELLED, error="cancelled by user")
    return elsewhere


async def test_resume_verification_is_offered_exactly_for_escalation_cancellations(
    api_stack, api_client
) -> None:
    """Resume-verification is offered exactly for escalation-cancelled runs.

    The GET reports eligibility; the POST requeues a cancelled run for a
    gates-only resume. Anything else — an active run, a cancelled run the
    user stopped some other way, an unknown id — is refused.
    """
    store = api_stack.store
    worker = api_stack.worker
    escalation = await given_a_run_cancelled_at_escalation(store)
    elsewhere = await given_a_run_cancelled_elsewhere(store)

    # given the eligibility the cockpit asks about
    eligible = await api_client.get(f"/api/runs/{escalation.id}/resume-verification")
    assert eligible.status_code == 200
    assert eligible.json() == {"eligible": True}
    refused_before = await api_client.get(f"/api/runs/{elsewhere.id}/resume-verification")
    assert refused_before.status_code == 200
    assert refused_before.json() == {"eligible": False}

    # when the cancelled run resumes its verification
    response = await api_client.post(f"/api/runs/{escalation.id}/resume-verification")

    # then it is requeued for a gates-only resume, and the worker woke
    assert response.status_code == 202
    resumed = response.json()
    assert resumed["id"] == escalation.id
    assert resumed["status"] == RunStatus.QUEUED.value

    row = await store.get_run(escalation.id)
    assert row is not None
    assert row.status is RunStatus.QUEUED
    assert row.resume_verify is True
    # The eligibility the cockpit sees follows the new status.
    assert await store.escalation_cancel_eligible(escalation.id) is True

    # while a second resume, an ineligible run, and an unknown id are refused
    again = await api_client.post(f"/api/runs/{escalation.id}/resume-verification")
    assert again.status_code == 409
    ineligible = await api_client.post(f"/api/runs/{elsewhere.id}/resume-verification")
    assert ineligible.status_code == 409
    missing = await api_client.post("/api/runs/run_unknown/resume-verification")
    assert missing.status_code == 404
    missing_get = await api_client.get("/api/runs/run_unknown/resume-verification")
    assert missing_get.status_code == 404

    assert worker.woke is True
