"""Deterministic gate for the test factory.

Needs no Docker and no model, but exercises the same graph paths as the
containerized gate: failures produce a report the graph feeds back into the
agent session. ``fail_times`` fails the first N invocations of each gate
stage, so tests can model an agent that fixes the checks after one round.
"""

from __future__ import annotations

from pathlib import Path

from ..checks import CheckResult, GateOutcome
from ..config import Settings
from ..models import CheckSpec
from ..quality import QualityOutcome


class FakeQualityGate:
    """A quality gate that needs no analyzers and finds nothing."""

    def __init__(self, settings: Settings) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeQualityGate belongs to the test factory; set Settings(testing=True) "
                "in tests instead of production configuration."
            )

    async def run(
        self,
        workspace: Path,  # noqa: ARG002 - interface signature
        *,
        run_id: str,  # noqa: ARG002 - interface signature
        emit,  # noqa: ARG002 - interface signature
    ) -> QualityOutcome:
        return QualityOutcome(findings=[])


class FakeGate:
    def __init__(self, settings: Settings, *, fail_times: int = 0) -> None:
        if not settings.testing:
            raise RuntimeError(
                "FakeGate belongs to the test factory; set Settings(testing=True) "
                "in tests instead of production configuration."
            )
        self.fail_times = fail_times
        self.calls: dict[str, int] = {}
        self.last_setup_command = ""

    async def run(
        self,
        workspace: Path,  # noqa: ARG002 - interface signature
        checks: list[CheckSpec],
        *,
        run_id: str,  # noqa: ARG002 - interface signature
        emit,
        setup_command: str = "",
    ) -> GateOutcome:
        self.last_setup_command = setup_command
        stage = checks[0].stage if checks else "precommit"
        count = self.calls.get(stage, 0) + 1
        self.calls[stage] = count
        if count <= self.fail_times:
            await emit(
                "log",
                f"Fake gate failure #{count}",
                {"stream": "checks", "stage": stage},
            )
            return GateOutcome(
                results=[
                    CheckResult(
                        name=check.name,
                        command=check.command,
                        passed=False,
                        output=f"fake failure #{count}",
                    )
                    for check in checks
                ]
            )
        return GateOutcome(
            results=[
                CheckResult(name=check.name, command=check.command, passed=True, output="")
                for check in checks
            ]
        )
