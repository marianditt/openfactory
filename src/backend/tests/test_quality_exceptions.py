"""Human-granted quality exceptions: scopes, lifetime, isolation, and escalation.

Exceptions are granted over the HTTP API and observed through the graph, whose
quality gate here is a real `scan` of the files a test describes.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.automation.runner import GraphRunner
from openfactory.connectors.repos import register_repo_provider
from openfactory.models import InterruptStatus, RunCreate, RunStatus
from openfactory.quality import Finding, QualityOutcome, scan
from openfactory.testing import (
    FakeAgent,
    FakeGate,
    FakeOrchestratorAgent,
    FixtureRepoProvider,
)

URL = "/api/quality-exceptions"
ALPHA = "owner/alpha"
BETA = "owner/beta"
REASON = "Accepted by a human."
EXPIRY = date(2030, 6, 15)
SCOPES = ["finding", "rule", "path"]

register_repo_provider("fixture", FixtureRepoProvider)


@pytest.fixture
def stack(api_stack, tmp_path: Path):
    """The API stack, also able to run the graph; one failure escalates."""
    settings = api_stack.settings
    settings.checkpoints_path = tmp_path / "checkpoints.db"
    settings.mirrors_dir = tmp_path / "mirrors"
    settings.fixture_repo = Path(__file__).resolve().parents[3] / "fixtures" / "demo-repo"
    settings.repo_connector = "fixture"
    settings.attempts = 1
    return api_stack


# ── code under the gate ─────────────────────────────────────────────────────


def _function(name: str, base: int, params: str = "value") -> str:
    """A function of complexity 11; `base` makes its body distinct."""
    branches = "".join(
        f"    if value > {base + i}:\n        value -= {base + 50 + i}\n" for i in range(10)
    )
    return f"def {name}({params}):\n{branches}    return value\n"


def _wide_and_complex(base: int) -> str:
    """One function breaking two rules: complexity and parameter count."""
    return _function("sprawling", base, "value, b, c, d, e, f")


def _duplicated(prefix: str, header: str = "") -> dict[str, str]:
    block = "[" + ",\n".join(f"{prefix}{i}" for i in range(30)) + "];"
    return {
        f"{tag}.js": f"{header}head_{tag}\n{block}\ntail_{tag}\n" for tag in ("one", "two")
    }


def _write(root: Path, files: dict[str, str]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def _scan(tmp_path: Path, files: dict[str, str]) -> list[Finding]:
    root = tmp_path / f"probe{len(list(tmp_path.glob('probe*')))}"
    root.mkdir()
    return scan(_write(root, files))


class _ScanGate:
    """The quality gate without its container: a real scan of `files`."""

    def __init__(self, tmp_path: Path, files: dict[str, str]) -> None:
        self.tmp_path = tmp_path
        self.files = files
        self.calls = 0

    async def run(self, workspace, *, run_id, note) -> QualityOutcome:  # noqa: ARG002
        self.calls += 1
        return QualityOutcome(self.findings(Path(workspace)))

    def findings(self, workspace: Path) -> list[Finding]:  # noqa: ARG002
        return _scan(self.tmp_path, self.files)


class _WorkspaceGate(_ScanGate):
    """Writes `files` into the run's workspace and scans the workspace itself."""

    def findings(self, workspace: Path) -> list[Finding]:
        return scan(_write(workspace, self.files))


# ── driving the run ─────────────────────────────────────────────────────────


def _runner(stack, checkpointer, gate, **roles) -> GraphRunner:
    settings = stack.settings
    agent = roles.pop("agent", None) or FakeAgent(settings, ask=False)
    return GraphRunner(
        settings,
        stack.store,
        stack.app.state.recorder,
        checkpointer,
        agent,
        gate=FakeGate(settings),
        quality_gate=gate,
        **roles,
    )


async def _execute_next(stack, runner: GraphRunner):
    claimed = await stack.store.claim_next()
    assert claimed is not None
    await runner.execute(claimed)
    return await stack.store.get_run(claimed.id)


async def _start(stack, runner: GraphRunner, repo: str):
    await stack.store.create_run(RunCreate(task="Add a helper", repo=repo))
    return await _execute_next(stack, runner)


async def _pending(stack, run_id: str):
    (item,) = await stack.store.list_interrupts(run_id, InterruptStatus.PENDING)
    return item


def _findings(stack, run_id: str) -> str:
    """What the latest quality round of a run reported."""
    latest = list(stack.store.steps.results(run_id, "quality").values())[-1]
    return "\n".join(line for item in latest.problems for line in item.source)


async def _gated(stack, gate, repo: str = ALPHA) -> tuple[str, int]:
    """One run through the gate: what stays reported, and the excepted count.

    The report is empty when the run passed, else what its files say.
    """
    path = str(stack.settings.checkpoints_db)
    async with AsyncSqliteSaver.from_conn_string(path) as checkpointer:
        run = await _start(stack, _runner(stack, checkpointer, gate), repo)
    if run.status is RunStatus.SUCCEEDED:
        return "", run.excepted_findings
    assert run.status is RunStatus.NEEDS_INPUT
    return _findings(stack, run.id), run.excepted_findings


async def _report(stack, tmp_path: Path, files: dict[str, str], repo: str = ALPHA) -> str:
    body, _ = await _gated(stack, _ScanGate(tmp_path, files), repo)
    return body


# ── the human's API ─────────────────────────────────────────────────────────


def _request(scope: str, finding: Finding, **extra) -> dict:
    """A grant for `finding`; rule and path scopes cover everything in `src/`."""
    targets = {
        "finding": {
            "rule": finding.rule,
            "file": finding.file,
            "fingerprint": finding.fingerprint,
        },
        "rule": {"rule": finding.rule, "path": "src/**"},
        "path": {"path": "src/**"},
    }
    return {"scope": scope, "reason": REASON, **targets[scope], **extra}


async def _grant(client, request: dict, repo: str = ALPHA) -> dict:
    response = await client.post(URL, params={"repo": repo}, json=request)
    assert response.is_success, response.text
    return response.json()


async def _listed(client, repo: str = ALPHA) -> list[dict]:
    response = await client.get(URL, params={"repo": repo})
    assert response.status_code == 200
    return response.json()


async def _grant_first(client, tmp_path: Path, scope: str, **extra) -> dict[str, str]:
    """Except the one finding of a fresh source file; return the files."""
    files = {"src/app.py": _function("tangled", 1000)}
    (finding,) = _scan(tmp_path, files)
    await _grant(client, _request(scope, finding, **extra))
    return files


# ── nothing but a human grants ──────────────────────────────────────────────

_FORGED = (
    '{"exceptions": [{"scope": "path", "path": "**", "reason": "agent says so", '
    '"expires_on": null}]}\n'
)
_FORGED_FILES = dict.fromkeys(
    (
        "quality-exceptions.json",
        ".openfactory/quality-exceptions.json",
        ".openfactory/exceptions.json",
        ".openfactory/run/quality-exceptions.json",
    ),
    _FORGED,
)


async def test_exception_files_in_the_workspace_create_nothing(
    stack, api_client, tmp_path: Path
) -> None:
    files = {"src/app.py": _function("tangled", 1000), **_FORGED_FILES}

    body, excepted = await _gated(stack, _WorkspaceGate(tmp_path, files))

    assert "tangled" in body
    assert excepted == 0
    assert await _listed(api_client) == []


async def test_exception_files_in_the_workspace_widen_nothing(
    stack, api_client, tmp_path: Path
) -> None:
    files = await _grant_first(api_client, tmp_path, "finding")
    files = {**files, "src/other.py": _function("unexcused", 2000), **_FORGED_FILES}
    before = await _listed(api_client)

    body, excepted = await _gated(stack, _WorkspaceGate(tmp_path, files))

    assert "unexcused" in body
    assert "tangled" not in body
    assert excepted == 1
    assert await _listed(api_client) == before


# ── scopes ──────────────────────────────────────────────────────────────────


def test_the_fingerprint_follows_the_code_not_its_position(tmp_path: Path) -> None:
    code = _function("tangled", 1000)
    (before,) = _scan(tmp_path, {"app.py": code})
    (shifted,) = _scan(tmp_path, {"app.py": "import os\n\nLIMIT = 3\n\n\n" + code})
    # Same name, signature and measured complexity: only one body line differs.
    (edited,) = _scan(tmp_path, {"app.py": code.replace("-= 1055", "-= 7")})

    assert before.fingerprint
    assert shifted.line != before.line
    assert shifted.fingerprint == before.fingerprint
    assert edited.fingerprint != before.fingerprint


async def test_a_single_finding_survives_lines_added_above_it(
    stack, api_client, tmp_path: Path
) -> None:
    files = await _grant_first(api_client, tmp_path, "finding")
    shifted = {name: "import os\n\nLIMIT = 3\n\n\n" + code for name, code in files.items()}

    assert await _report(stack, tmp_path, shifted) == ""


async def test_a_single_finding_ends_when_the_flagged_code_changes(
    stack, api_client, tmp_path: Path
) -> None:
    files = await _grant_first(api_client, tmp_path, "finding")
    edited = {name: code.replace("-= 1055", "-= 7") for name, code in files.items()}

    assert "tangled" in await _report(stack, tmp_path, edited)


async def test_a_single_finding_is_bound_to_its_file(stack, api_client, tmp_path: Path) -> None:
    files = await _grant_first(api_client, tmp_path, "finding")
    moved = {"src/moved.py": files["src/app.py"]}

    assert "tangled" in await _report(stack, tmp_path, moved)


@pytest.mark.parametrize("scope", SCOPES)
async def test_a_human_exception_suppresses_a_source_rule_finding(
    stack, api_client, tmp_path: Path, scope: str
) -> None:
    files = {"src/app.py": "def run(text):\n    return eval(text)\n"}
    (finding,) = _scan(tmp_path, files)
    assert finding.rule == "python-dynamic-code"
    await _grant(api_client, _request(scope, finding))

    body, excepted = await _gated(stack, _ScanGate(tmp_path, files))

    assert (body, excepted) == ("", 1)


@pytest.mark.parametrize("scope", ["finding", "rule"])
async def test_one_rule_excepted_leaves_the_other_rule_reported(
    stack, api_client, tmp_path: Path, scope: str
) -> None:
    files = {"src/app.py": _wide_and_complex(1000)}
    findings = _scan(tmp_path, files)
    assert len({f.rule for f in findings}) == 2
    await _grant(api_client, _request(scope, findings[0]))

    body, excepted = await _gated(stack, _ScanGate(tmp_path, files))

    assert "sprawling" in body
    assert excepted == 1


@pytest.mark.parametrize("scope", ["rule", "path"])
async def test_path_scopes_survive_code_changes_inside_the_pattern_only(
    stack, api_client, tmp_path: Path, scope: str
) -> None:
    await _grant_first(api_client, tmp_path, scope)
    later = {
        "src/app.py": _function("rewritten", 3000),
        "src/deep/new.py": _function("added_later", 4000),
        "lib/outside.py": _function("outsider", 5000),
    }

    body, excepted = await _gated(stack, _ScanGate(tmp_path, later))

    assert "outsider" in body
    assert "rewritten" not in body
    assert "added_later" not in body
    assert excepted == 2


async def test_a_path_exception_covers_every_rule(stack, api_client, tmp_path: Path) -> None:
    await _grant_first(api_client, tmp_path, "path")
    files = {"src/app.py": _wide_and_complex(6000), **_duplicated("item")}
    files = {name if name.startswith("src/") else f"src/{name}": code for name, code in files.items()}

    assert await _report(stack, tmp_path, files) == ""


@pytest.mark.parametrize(("prefix", "stays_excepted"), [("item", True), ("other", False)])
async def test_a_duplication_finding_follows_its_flagged_block(
    stack, api_client, tmp_path: Path, prefix: str, stays_excepted: bool
) -> None:
    findings = _scan(tmp_path, _duplicated("item"))
    assert findings
    for finding in findings:
        await _grant(api_client, _request("finding", finding))

    later = _duplicated(prefix, header="added_above\n")

    assert (await _report(stack, tmp_path, later) == "") is stays_excepted


# ── reason, expiry, revocation ──────────────────────────────────────────────


@pytest.mark.parametrize(
    "reason",
    [{}, {"reason": ""}, {"reason": "  \n\t "}, {"reason": None}],
    ids=["missing", "empty", "blank", "null"],
)
@pytest.mark.parametrize("scope", SCOPES)
async def test_a_grant_without_a_reason_is_refused(
    api_client, tmp_path: Path, scope: str, reason: dict
) -> None:
    (finding,) = _scan(tmp_path, {"src/app.py": _function("tangled", 1000)})
    request = _request(scope, finding)
    del request["reason"]

    response = await api_client.post(URL, params={"repo": ALPHA}, json={**request, **reason})

    assert response.status_code in (400, 422)
    assert await _listed(api_client) == []


@pytest.mark.parametrize("pattern", ["src/{a,b", "src/[z-a]"], ids=["brace", "class"])
@pytest.mark.parametrize("scope", ["rule", "path"])
async def test_a_grant_with_an_invalid_path_pattern_is_refused(
    api_client, tmp_path: Path, scope: str, pattern: str
) -> None:
    (finding,) = _scan(tmp_path, {"src/app.py": _function("tangled", 1000)})
    request = _request(scope, finding, path=pattern)

    response = await api_client.post(URL, params={"repo": ALPHA}, json=request)

    assert response.status_code == 422, response.text
    assert await _listed(api_client) == []


@pytest.fixture
def set_today(monkeypatch: pytest.MonkeyPatch):
    """Set the date exceptions are judged against; it starts before `EXPIRY`."""

    def _set(day: date) -> None:
        monkeypatch.setattr("openfactory.quality_exceptions.today", lambda: day)

    _set(date(2030, 6, 1))
    return _set


@pytest.fixture
def client_stack(stack, api_client):
    return stack, api_client


@pytest.mark.parametrize(
    "case",
    [(date(2030, 6, 14), False), (date(2030, 6, 16), True)],
    ids=["day-before", "day-after"],
)
@pytest.mark.parametrize("scope", SCOPES)
async def test_an_exception_ends_after_its_expiry_date(
    client_stack, tmp_path: Path, set_today, scope: str, case: tuple[date, bool]
) -> None:
    (stack, client), (today, reported) = client_stack, case
    files = await _grant_first(client, tmp_path, scope, expires_on=EXPIRY.isoformat())
    set_today(today)

    body, excepted = await _gated(stack, _ScanGate(tmp_path, files))

    assert ("tangled" in body) is reported
    assert excepted == (0 if reported else 1)


@pytest.mark.parametrize("scope", SCOPES)
async def test_revocation_reports_the_finding_again(
    stack, api_client, tmp_path: Path, scope: str
) -> None:
    files = await _grant_first(api_client, tmp_path, scope)
    assert await _report(stack, tmp_path, files) == ""
    (granted,) = await _listed(api_client)

    revoked = await api_client.delete(f"{URL}/{granted['id']}", params={"repo": ALPHA})

    assert revoked.is_success
    assert await _listed(api_client) == []
    assert "tangled" in await _report(stack, tmp_path, files)


# ── repositories, count, listing ────────────────────────────────────────────


@pytest.mark.parametrize("scope", SCOPES)
async def test_an_exception_stays_in_its_repository(
    stack, api_client, tmp_path: Path, scope: str
) -> None:
    files = await _grant_first(api_client, tmp_path, scope)

    assert "tangled" in await _report(stack, tmp_path, files, repo=BETA)
    assert await _report(stack, tmp_path, files, repo=ALPHA) == ""


@pytest.mark.parametrize("granted", [0, 1, 2, 3])
async def test_the_run_counts_exactly_the_excepted_findings(
    stack, api_client, tmp_path: Path, granted: int
) -> None:
    files = {f"src/m{i}.py": _function(f"handler_{i}", 1000 * (i + 1)) for i in range(3)}
    findings = _scan(tmp_path, files)
    assert len(findings) == 3
    for finding in findings[:granted]:
        await _grant(api_client, _request("finding", finding))

    body, excepted = await _gated(stack, _ScanGate(tmp_path, files))

    assert excepted == granted
    assert (body == "") is (granted == 3)


@pytest.mark.parametrize("expires_on", [None, "2099-01-31"])
@pytest.mark.parametrize("scope", SCOPES)
async def test_the_listing_shows_scope_reason_and_dates(
    api_client, tmp_path: Path, scope: str, expires_on: str | None
) -> None:
    await _grant_first(
        api_client, tmp_path, scope, reason="Vendored code.", expires_on=expires_on
    )

    (entry,) = await _listed(api_client)

    assert entry["id"]
    assert (entry["scope"], entry["reason"]) == (scope, "Vendored code.")
    assert entry["expires_on"] == expires_on
    assert datetime.fromisoformat(entry["created_at"]).year >= 2026


async def test_the_listing_shows_every_exception_of_the_repository(api_client) -> None:
    grants = [
        {"scope": "path", "path": "vendor/**", "reason": "Vendored.", "expires_on": None},
        {"scope": "path", "path": "gen/**", "reason": "Generated.", "expires_on": "2099-01-31"},
    ]
    for request in grants:
        await _grant(api_client, request)

    entries = await _listed(api_client)

    shown = {(e["scope"], e["reason"], e["expires_on"]) for e in entries}
    assert shown == {(g["scope"], g["reason"], g["expires_on"]) for g in grants}
    assert len(entries) == 2
    assert all(entry["created_at"] for entry in entries)


async def test_revoking_one_exception_keeps_the_others_listed(api_client) -> None:
    for path in ("vendor/**", "gen/**"):
        await _grant(api_client, {"scope": "path", "path": path, "reason": path})
    first, second = await _listed(api_client)

    revoked = await api_client.delete(f"{URL}/{first['id']}", params={"repo": ALPHA})

    assert revoked.is_success
    assert await _listed(api_client) == [second]


async def test_the_listing_excludes_other_repositories(api_client) -> None:
    for repo, path in ((ALPHA, "alpha/**"), (BETA, "beta/**")):
        await _grant(api_client, {"scope": "path", "path": path, "reason": repo}, repo)

    for repo in (ALPHA, BETA):
        assert [entry["reason"] for entry in await _listed(api_client, repo)] == [repo]


# ── granting at the escalation ──────────────────────────────────────────────

_ESCALATED = {
    "src/first.py": _function("first_offender", 1000),
    "src/second.py": _function("second_offender", 2000),
}


class _Escalated:
    """A run paused at the quality gate's escalation, ready to be answered."""

    def __init__(self, stack, client, tmp_path: Path, checkpointer) -> None:
        self.stack = stack
        self.client = client
        self.gate = _ScanGate(tmp_path, _ESCALATED)
        self.agent = FakeAgent(stack.settings, ask=False)
        self.orchestrator = FakeOrchestratorAgent(stack.settings)
        self.runner = _runner(
            stack, checkpointer, self.gate, agent=self.agent, orchestrator=self.orchestrator
        )
        self.run_id = ""

    async def start(self) -> None:
        self.run_id = (await _start(self.stack, self.runner, ALPHA)).id

    async def grant(self, files: list[str], reason: str, remark: str | None = None):
        item = await _pending(self.stack, self.run_id)
        selected = [
            {key: finding[key] for key in ("rule", "file", "fingerprint")}
            for finding in item.payload["findings"]
            if finding["file"] in files
        ]
        assert len(selected) == len(files)
        return await self.client.post(
            f"/api/runs/{self.run_id}/interrupts/{item.id}/respond",
            json={
                "response": "Continue",
                "prompt": remark,
                "exceptions": {"findings": selected, "reason": reason, "expires_on": None},
            },
        )

    async def attempts(self) -> int:
        config = {"configurable": {"thread_id": self.run_id}}
        return (await self.runner.graph.aget_state(config)).values.get("attempts", 0)

    def agent_rounds(self) -> tuple[int, int]:
        return len(self.agent.sent_runs), len(self.orchestrator.sent_reports)


@pytest.fixture
async def escalated(stack, api_client, tmp_path: Path):
    path = str(stack.settings.checkpoints_db)
    async with AsyncSqliteSaver.from_conn_string(path) as checkpointer:
        paused = _Escalated(stack, api_client, tmp_path, checkpointer)
        await paused.start()
        yield paused


async def test_granting_at_the_escalation_reruns_the_gate_uncounted(escalated) -> None:
    attempts, rounds = await escalated.attempts(), escalated.agent_rounds()

    response = await escalated.grant(list(_ESCALATED), REASON)
    assert response.status_code == 200, response.text
    run = await _execute_next(escalated.stack, escalated.runner)

    assert run.status is RunStatus.SUCCEEDED
    assert run.excepted_findings == 2
    assert escalated.gate.calls == 2
    assert escalated.agent_rounds() == rounds
    assert await escalated.attempts() <= attempts
    entries = await _listed(escalated.client)
    assert [(e["scope"], e["reason"]) for e in entries] == [("finding", REASON)] * 2


async def test_granting_only_the_selected_finding_keeps_the_other(escalated) -> None:
    attempts = await escalated.attempts()

    assert (await escalated.grant(["src/first.py"], REASON)).status_code == 200
    run = await _execute_next(escalated.stack, escalated.runner)

    assert run.status is RunStatus.NEEDS_INPUT
    assert run.excepted_findings == 1
    report = _findings(escalated.stack, run.id)
    assert "second_offender" in report
    assert "first_offender" not in report
    assert len(await _listed(escalated.client)) == 1
    assert await escalated.attempts() <= attempts


async def test_a_remark_beside_a_grant_waits_for_the_orchestrator(escalated) -> None:
    """The gate runs again first; what the human says next is added to it."""
    response = await escalated.grant(["src/first.py"], REASON, "Split it next time.")
    assert response.status_code == 200, response.text
    assert response.json()["prompt"] == "Split it next time."
    heard = len(escalated.orchestrator.sent_answers)
    await _execute_next(escalated.stack, escalated.runner)
    assert len(escalated.orchestrator.sent_answers) == heard

    item = await _pending(escalated.stack, escalated.run_id)
    await escalated.stack.store.answer_interrupt(
        escalated.run_id, item.id, "Continue", prompt="Start with the second."
    )
    await _execute_next(escalated.stack, escalated.runner)

    assert (
        escalated.orchestrator.sent_answers[heard]
        == "Split it next time.\n\nStart with the second."
    )


@pytest.mark.parametrize("reason", ["", "   "])
async def test_the_escalation_refuses_a_grant_without_a_reason(escalated, reason: str) -> None:
    response = await escalated.grant(["src/first.py"], reason)

    assert response.status_code in (400, 409, 422)
    assert (await _pending(escalated.stack, escalated.run_id)).response is None
    assert await _listed(escalated.client) == []
