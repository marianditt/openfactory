"""A run through the app as it is served in production.

Only the containers are scripted: what a program does in its own is played here,
and everything the backend does around it is real.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from conftest import REPO_ROOT
from scheduling_support import eventually
from support import client_for

from openfactory.connectors.repos import DirectoryRepoProvider, register_repo_provider
from openfactory.models import AgentRole, ModelChoice, RunCreate, RunStatus, RunWorkflow
from openfactory.readiness import RuntimeReadiness, always_ready
from openfactory.sandbox import SandboxResult
from openfactory.testing.agents import (
    DEMO_PLAN,
    approval,
    commit_call,
    finished,
    task_for,
)

app_module = importlib.import_module("openfactory.api.app")

MODEL = ModelChoice(account="opencode", model="opencode/big-pickle")


class Containers:
    """Answers for the program in each container, by its role."""

    def __init__(self) -> None:
        self.calls = {
            AgentRole.ORCHESTRATOR: [
                task_for("tester", "Test it."),
                task_for("implementer", "Write it."),
                commit_call("Add a report"),
            ],
            AgentRole.TESTER: [finished("Added a test")],
            AgentRole.IMPLEMENTER: [finished("Added the report")],
            AgentRole.IMPLEMENTATION_REVIEWER: [approval()],
            AgentRole.PLANNER: [("send_plan", DEMO_PLAN)],
            AgentRole.PLAN_REVIEWER: [approval()],
        }
        self.files = {
            AgentRole.TESTER: "tests/test_report.py",
            AgentRole.IMPLEMENTER: "src/demo/report.py",
        }

    async def run(self, workspace: Path, command: list[str], **options) -> SandboxResult:
        agent = options["labels"].get("openfactory.agent")
        if agent is None:
            said = json.dumps({"findings": []}) if options["role"] == "quality" else "fine"
            return SandboxResult(0, said, "", command)
        name, message = self.calls[agent].pop(0)
        if agent in self.files:
            (workspace / self.files[agent]).write_text("REPORT = 1\n", encoding="utf-8")
        out = next(Path(source) for source, target in options["volumes"] if target == "/out")
        sent = json.dumps({"tool": name, "message": message})
        (out / "message.json").write_text(sent, encoding="utf-8")
        await options["on_line"](json.dumps({"type": "text", "part": {"text": "Done."}}))
        return SandboxResult(0, "", "", command)


@pytest.fixture
def _production(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings of an installed factory, with nothing of this machine's Docker."""
    for name, value in {
        "STATE_DIR": tmp_path,
        "TESTING": "false",
        "REPO_CONNECTOR": "whole-run",
        "AGENT_PROXY_URL": "http://backend:3128",
        "CHECKS_DIND": "false",
    }.items():
        monkeypatch.setenv(f"OPENFACTORY_{name}", str(value))
    containers = Containers()

    async def run(self, workspace, command, **options):  # noqa: ARG001
        return await containers.run(workspace, command, **options)

    async def image(self, harness) -> str:  # noqa: ARG001
        return harness.name

    async def no_containers() -> int:
        return 0

    class Proxy:
        def close(self) -> None:
            pass

    async def serve() -> Proxy:
        return Proxy()

    def readiness(settings, store, **options) -> RuntimeReadiness:
        return RuntimeReadiness(
            settings, store, probe=always_ready(), settle_seconds=0, **options
        )

    monkeypatch.setattr("openfactory.sandbox.docker.DockerSandbox.run", run)
    monkeypatch.setattr("openfactory.accounts.Accounts.ensure_image", image)
    monkeypatch.setattr("openfactory.agents.sessions._remove_stray_containers", no_containers)
    monkeypatch.setattr("openfactory.egress.serve", serve)
    monkeypatch.setattr(app_module, "RuntimeReadiness", readiness)
    register_repo_provider(
        "whole-run",
        lambda settings: DirectoryRepoProvider(settings, REPO_ROOT / "fixtures" / "demo-repo"),
    )


@pytest.mark.usefixtures("_production")
@pytest.mark.parametrize(
    ("workflow", "status", "phases"),
    [
        (
            RunWorkflow.IMPLEMENT,
            RunStatus.SUCCEEDED,
            "human prepare orchestrator tester orchestrator implementer orchestrator "
            "commit rebase checks quality tests implementation_reviewer done",
        ),
        (
            RunWorkflow.PLAN,
            RunStatus.NEEDS_INPUT,
            "human prepare interview plan_reviewer confirm",
        ),
    ],
)
async def test_every_agent_works_in_the_app_as_it_is_served(
    workflow: RunWorkflow, status: RunStatus, phases: str
) -> None:
    app = app_module.create_app()
    async with app.router.lifespan_context(app), client_for(app) as client:
        store = app.state.store
        await store.set_login(MODEL.account, "login")
        await store.set_agent_models({role: [MODEL] for role in AgentRole})
        run = await store.create_run(RunCreate(task="Add a report", workflow=workflow))
        app.state.worker.wake()

        async def ended() -> bool:
            return (await store.get_run(run.id)).status not in ("queued", "running")

        await eventually(ended)

        found = await store.get_run(run.id)
        assert (found.status, found.error) == (status, None)
        steps = (await client.get(f"/api/runs/{run.id}/steps")).json()
        assert [step["phase"] for step in steps] == phases.split()
        assert {step["outcome"] for step in steps} <= {None, "ok", "skipped"}
