"""Gate rounds as files: complete, readable, listed, and served."""

from pathlib import Path

from openfactory import gate_reports
from openfactory.agents import dossier
from openfactory.agents.base import AgentSend
from openfactory.models import GateStep, RunCreate


def _failed(name: str = "tests", **values) -> GateStep:
    return GateStep(name=name, passed=False, exit_code=1, seconds=2.0, **values)


def _text(workspace: Path, gate_round, position: int = 0) -> str:
    return gate_reports.read_output(workspace, gate_round, gate_round.steps[position])


def test_the_whole_output_of_every_step_is_kept(tmp_path: Path) -> None:
    long = "".join(f"line {number}\n" for number in range(50_000))
    passed = GateStep(name="lint", passed=True, exit_code=0)

    saved = gate_reports.save_round(tmp_path, "tests", [(_failed(), long), (passed, "fine")])

    assert saved.passed is False
    assert _text(tmp_path, saved) == long
    assert saved.steps[0].lines == 50_000
    assert _text(tmp_path, saved, 1) == "fine\n"
    assert gate_reports.load_round(tmp_path, saved.id) == saved


def test_output_is_readable_and_long_lines_lose_nothing(tmp_path: Path) -> None:
    line = "".join(chr(ord("a") + number % 26) for number in range(5000))
    output = f"\x1b[31mred\x1b[0m\r\n10%\r20%\n\n{line}\n"

    saved = gate_reports.save_round(tmp_path, "checks", [(_failed(), output), (_failed(), " \n")])

    text = _text(tmp_path, saved)
    assert text.startswith("red\n10%\n20%\n\n")
    folded = text.removeprefix("red\n10%\n20%\n\n").splitlines()
    assert max(map(len, folded)) < 2000
    assert "".join(folded) == line


def test_a_step_without_output_says_so(tmp_path: Path) -> None:
    saved = gate_reports.save_round(tmp_path, "checks", [(_failed(), "")])
    assert _text(tmp_path, saved) == "(no output)\n"


def test_steps_of_one_name_keep_their_own_files(tmp_path: Path) -> None:
    saved = gate_reports.save_round(
        tmp_path, "checks", [(_failed("setup"), "first"), (_failed("setup"), "second")]
    )
    assert [_text(tmp_path, saved, position) for position in (0, 1)] == ["first\n", "second\n"]


def test_rounds_are_numbered_and_an_interrupted_one_does_not_count(tmp_path: Path) -> None:
    assert gate_reports.list_rounds(tmp_path) == []
    first = gate_reports.save_round(tmp_path, "checks", [(_failed(), "x")])
    (tmp_path / gate_reports.GATES_DIR / "0002-quality").mkdir()
    third = gate_reports.save_round(tmp_path, "tests", [(_failed(), "x")])

    assert [first.id, third.id] == ["0001-checks", "0003-tests"]
    assert gate_reports.list_rounds(tmp_path) == [first, third]


def test_the_inbox_points_to_the_files_and_repeats_nothing(tmp_path: Path) -> None:
    saved = gate_reports.save_round(
        tmp_path,
        "tests",
        [(GateStep(name="unit", passed=True), "ok"), (_failed("e2e"), "secret traceback")],
    )

    text = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        1,
        AgentSend(task="Add it", workspace=tmp_path, check_report=saved.id),
    ).read_text(encoding="utf-8")

    path = f"{gate_reports.GATES_DIR}/{saved.id}/02-e2e.log"
    assert f"- e2e: failed with exit code 1, `{path}` (1 lines)" in text
    assert (tmp_path / path).is_file()
    assert text.index("- e2e") < text.index("- unit: passed")
    assert "secret traceback" not in text


def test_later_rounds_still_name_the_latest_failed_gate(tmp_path: Path) -> None:
    """After a delegate's round or a change of model, the files are still found."""
    request = AgentSend(task="Add it", workspace=tmp_path)

    def inbox(number: int) -> str:
        path = dossier.write_inbox(tmp_path, "orchestrator", number, request)
        return path.read_text(encoding="utf-8")

    assert "The latest gate round" not in inbox(1)
    failed = gate_reports.save_round(tmp_path, "tests", [(_failed(), "x")])
    assert failed.id in inbox(2)
    gate_reports.save_round(tmp_path, "tests", [(GateStep(name="tests", passed=True), "x")])
    assert "The latest gate round" not in inbox(3)


def test_only_the_orchestrators_view_holds_the_files(tmp_path: Path) -> None:
    saved = gate_reports.save_round(tmp_path, "tests", [(_failed(), "x")])
    request = AgentSend(task="Add it", brief="Do it.", workspace=tmp_path)
    for role in ("orchestrator", "tester", "implementer", "implementation_reviewer"):
        view = tmp_path / f"view-{role}"
        view.mkdir()
        (view / ".openfactory").mkdir()
        dossier.prepare_round(tmp_path, role, request)
        dossier.publish_round(tmp_path, role, view)
        found = [path.name for path in view.rglob("*.log")]
        assert found == ([saved.steps[0].output] if role == "orchestrator" else [])


async def test_the_api_lists_the_rounds_and_serves_their_files(api_stack, api_client) -> None:
    run = await api_stack.store.create_run(RunCreate(task="Report"))
    url = f"/api/runs/{run.id}/reports"
    assert (await api_client.get(url)).json() == []

    workspace = api_stack.settings.workspaces_dir / run.id
    saved = gate_reports.save_round(workspace, "tests", [(_failed(), "full output")])
    (workspace / "private.txt").write_text("x", encoding="utf-8")

    (listed,) = (await api_client.get(url)).json()
    assert (listed["id"], listed["passed"]) == (saved.id, False)
    output = await api_client.get(f"{url}/{saved.id}/{listed['steps'][0]['output']}")
    assert output.text == "full output\n"
    assert "attachment" in output.headers["content-disposition"]

    for missing in (
        f"{url}/{saved.id}/round.json",
        f"{url}/{saved.id}/..%2F..%2Fprivate.txt",
        f"{url}/9999-tests/01-tests.log",
        "/api/runs/run_unknown/reports",
    ):
        assert (await api_client.get(missing)).status_code == 404
