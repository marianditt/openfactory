import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openfactory.agents.base import AgentHandle
from openfactory.agents.opencode import OpenCodeAgent, fix_prompt, implement_prompt
from openfactory.agents.runtime import (
    SESSION_MOUNT,
    AgentRuntime,
    looks_like_auth_failure,
    looks_rate_limited,
)
from openfactory.config import Settings
from openfactory.opencode.bundle import (
    DEFAULT_IMPLEMENTER_SKILL,
    DEFAULT_PLANNER_SKILL,
    agent_skill,
    parse_result,
    write_bundle,
)
from openfactory.opencode.gateway import GatewayKey
from openfactory.sandbox.docker import SandboxResult


def test_extracts_ndjson_error_message() -> None:
    from openfactory.agents.opencode import _error_message

    payload = {
        "type": "error",
        "error": {
            "type": "provider.auth",
            "message": "litellm.AuthenticationError: Invalid credential",
        },
    }
    assert _error_message(payload) == "litellm.AuthenticationError: Invalid credential"
    assert _error_message({"type": "text", "part": {"type": "text", "text": "hi"}}) is None
    assert _error_message({"type": "error", "error": "plain message"}) == "plain message"


def test_parses_json_event_stream() -> None:
    events = [
        {"type": "step_start", "part": {"type": "step-start"}},
        {
            "type": "text",
            "part": {
                "type": "text",
                "text": (
                    'OPENFACTORY_RESULT: {"status":"done","summary":"from ndjson",'
                    '"changed_files":["a.py"]}'
                ),
            },
        },
        {"type": "step_finish", "part": {"type": "step-finish"}},
    ]
    text = "\n".join(json.dumps(event) for event in events)
    result = parse_result(text)
    assert result.status == "done"
    assert result.summary == "from ndjson"
    assert result.changed_files == ["a.py"]
    assert "step_start" not in result.text


def test_parses_sentinel() -> None:
    text = 'Some output\nOPENFACTORY_RESULT: {"status":"question","question":"Which DB?"}'
    result = parse_result(text)
    assert result.status == "question"
    assert result.question == "Which DB?"


def test_parses_fenced_json_fallback() -> None:
    text = 'Done.\n```json\n{"status":"done","summary":"ok","changed_files":["a.py"]}\n```'
    result = parse_result(text)
    assert result.status == "done"
    assert result.summary == "ok"
    assert result.changed_files == ["a.py"]


def test_parses_planner_issue_drafts() -> None:
    # The planner's result carries the drafted issues; only shaped drafts
    # survive, and the plan graph validates the rest.
    text = (
        'Plan ready.\nOPENFACTORY_RESULT: {"status":"done","summary":"planned",'
        '"issues":[{"title":"Add a report","cluster":"reporting","body":"Goal: a report"},'
        '"junk","not-a-dict"]}'
    )
    result = parse_result(text)
    assert result.status == "done"
    assert result.issues == [
        {"title": "Add a report", "cluster": "reporting", "body": "Goal: a report"}
    ]


def test_degrades_to_prose() -> None:
    done = parse_result("Implemented it.")
    assert done.status == "done"
    assert done.summary == "Implemented it."


def test_prompts_carry_the_result_protocol() -> None:
    implement = implement_prompt("Add a feature", "Yes please", "Files:\n- a.py")
    assert "Add a feature" in implement
    assert "Yes please" in implement
    assert "OPENFACTORY_RESULT" in implement
    # The factory runs the checks; the agent must not.
    assert "Do not run static checks" in implement

    fix = fix_prompt('Check "lint" failed:\nE501')
    assert "static checks" in fix.lower()
    assert "E501" in fix
    assert "you do not need to run" in fix
    assert "OPENFACTORY_RESULT" in fix


def test_plan_prompt_carries_the_interview_contract() -> None:
    from openfactory.agents.opencode import plan_prompt

    first = plan_prompt("A reporting feature", None, "Files:\n- a.py")
    assert "A reporting feature" in first
    assert "No answer yet" in first
    assert "ask exactly one focused question" in first
    assert "never modify anything" in first
    assert "OPENFACTORY_RESULT" in first

    second = plan_prompt("A reporting feature", "Target the demo area", "Files:\n- a.py")
    assert "Target the demo area" in second
    assert "continues an interview" in second


def test_default_skill_sets_the_factory_policy() -> None:
    assert "OpenFactory" in DEFAULT_IMPLEMENTER_SKILL
    assert "You are an agent operating inside **OpenFactory**" in DEFAULT_IMPLEMENTER_SKILL
    # The core rule: checks belong to the automation, not the agent.
    assert "Do **not** run static checks" in DEFAULT_IMPLEMENTER_SKILL
    assert "<check_report>" in DEFAULT_IMPLEMENTER_SKILL
    assert "pytest" in DEFAULT_IMPLEMENTER_SKILL


def test_planner_skill_sets_the_planning_policy() -> None:
    assert "planner" in DEFAULT_PLANNER_SKILL.lower()
    # The interview asks one question at a time and stops when nothing
    # material is missing; issues are small, self-contained, brief, clustered.
    assert "one question at a time" in DEFAULT_PLANNER_SKILL
    assert "**Small**" in DEFAULT_PLANNER_SKILL
    assert "**Clustered**" in DEFAULT_PLANNER_SKILL
    assert "never modify, commit, or push" in DEFAULT_PLANNER_SKILL


def test_agent_skill_prefers_the_operator_file(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, skills_dir=tmp_path / "skills")
    assert agent_skill(settings, "implementer", DEFAULT_IMPLEMENTER_SKILL) == DEFAULT_IMPLEMENTER_SKILL

    custom = tmp_path / "skills" / "implementer" / "SKILL.md"
    custom.parent.mkdir(parents=True)
    custom.write_text("# My own skill\n\nBe terse.\n", encoding="utf-8")
    assert agent_skill(settings, "implementer", DEFAULT_IMPLEMENTER_SKILL) == (
        "# My own skill\n\nBe terse.\n"
    )

    # An empty file falls back to the default rather than blanking the skill.
    custom.write_text("   \n", encoding="utf-8")
    assert agent_skill(settings, "implementer", DEFAULT_IMPLEMENTER_SKILL) == DEFAULT_IMPLEMENTER_SKILL


def test_write_bundle_injects_the_resolved_skill(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, skills_dir=tmp_path / "skills")
    custom = tmp_path / "skills" / "implementer" / "SKILL.md"
    custom.parent.mkdir(parents=True)
    custom.write_text("# Operator skill\n\nNever run tests yourself.\n", encoding="utf-8")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings)

    injected = (workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert injected == "# Operator skill\n\nNever run tests yourself.\n"
    # The workspace instructions carry the same policy.
    agents_md = (workspace / "AGENTS.md").read_text(encoding="utf-8")
    assert "never do those yourself" in agents_md.lower()
    implementer_md = (workspace / ".opencode" / "agents" / "factory-implementer.md").read_text(
        encoding="utf-8"
    )
    assert "Never run" in implementer_md


def test_write_bundle_binds_the_switched_model(tmp_path: Path) -> None:

    settings = Settings(_env_file=None, skills_dir=tmp_path / "skills")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    write_bundle(workspace, settings)
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    coder = config["providers"]["factory"]["models"]["coder"]
    assert coder["modelID"] == "coder"

    write_bundle(workspace, settings, model_id="switch/kimi-k3")
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    coder = config["providers"]["factory"]["models"]["coder"]
    # The OpenCode alias stays `factory/coder`; only its binding moves to the
    # gateway's switch namespace.
    assert coder["modelID"] == "switch/kimi-k3"
    assert config["model"] == settings.coder_model


def test_write_bundle_planner_agent(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, skills_dir=tmp_path / "skills")
    custom = tmp_path / "skills" / "planner" / "SKILL.md"
    custom.parent.mkdir(parents=True)
    custom.write_text("# Operator planner skill\n\nInterview well.\n", encoding="utf-8")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings, agent="planner")

    injected = (workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert injected == "# Operator planner skill\n\nInterview well.\n"
    agents_md = (workspace / "AGENTS.md").read_text(encoding="utf-8")
    assert "planning" in agents_md
    planner_md = (workspace / ".opencode" / "agents" / "factory-planner.md").read_text(
        encoding="utf-8"
    )
    # The planner rides its own alias and its result protocol carries issues.
    assert f"model: {settings.planner_model}" in planner_md
    assert '"issues"' in planner_md
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert config["default_agent"] == "factory-planner"
    assert config["providers"]["factory"]["models"]["planner"]["modelID"] == "planner"


def test_write_bundle_binds_the_planners_switched_model(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, skills_dir=tmp_path / "skills")
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    write_bundle(workspace, settings, planner_model_id="switch/haiku-cheap", agent="planner")
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    # Only the planner's binding moves; the coder alias is untouched.
    assert models["planner"]["modelID"] == "switch/haiku-cheap"
    assert models["coder"]["modelID"] == "coder"


async def test_agent_send_uses_the_operators_model_choice(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Done."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"ok"}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model="kimi-k3"))
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "done"

    # The chosen model rides the switch namespace behind the stable alias.

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    coder = config["providers"]["factory"]["models"]["coder"]
    assert coder["modelID"] == "switch/kimi-k3"
    # And the session key covers both agents' aliases plus the switched model.
    assert keys.issued[0][3] == ["coder", "planner", "switch/*"]


async def test_agent_send_without_an_override_keeps_the_default(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Done."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"ok"}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model=None))
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    coder = config["providers"]["factory"]["models"]["coder"]
    assert coder["modelID"] == "coder"


async def test_agent_send_planner_uses_the_planner_role(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Planned."}}\n'
        'OPENFACTORY_RESULT: {"status":"question","question":"Which area first?"}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model=None), agent="planner")
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="A reporting feature",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "question"
    assert result.question == "Which area first?"

    command = sandbox.calls[0]["command"]
    assert "factory-planner" in command
    assert settings.planner_model in command
    prompt = command[-1]
    assert "Refine the following feature idea" in prompt

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert config["default_agent"] == "factory-planner"


async def test_agent_send_planner_binds_the_operators_choice(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        'OPENFACTORY_RESULT: {"status":"done","summary":"planned",'
        '"issues":[{"title":"Add a report","cluster":"reporting","body":"Goal"}]}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model="haiku-cheap"), agent="planner")
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="A reporting feature",
        answer="Target the demo area",
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "done"
    assert result.issues == [
        {"title": "Add a report", "cluster": "reporting", "body": "Goal"}
    ]

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    assert models["planner"]["modelID"] == "switch/haiku-cheap"
    assert models["coder"]["modelID"] == "coder"


# ── persistent-session runtime ────────────────────────────────────────────────


class _StubKeys:
    def __init__(self) -> None:
        self.issued: list[tuple[str, str, str | None, list[str] | None]] = []
        self.revoked: list[str] = []

    async def issue(
        self,
        run_id: str,
        phase: str,
        *,
        duration: str | None = None,
        models: list[str] | None = None,
    ):
        self.issued.append((run_id, phase, duration, models))
        return GatewayKey(key=f"sk-{run_id}-{len(self.issued)}", alias=f"{run_id}-{phase}")

    async def revoke(self, key: GatewayKey) -> None:
        self.revoked.append(key.key)


class _StubSandbox:
    """Stands in for DockerSandbox; scripts results per invocation."""

    def __init__(self, settings: Settings, results: list[SandboxResult]) -> None:
        self.settings = settings
        self.results = list(results)
        self.calls: list[dict] = []

    async def run(
        self,
        workspace,
        command,
        *,
        run_id,
        on_line=None,
        llm_key=None,
        labels=None,
        volumes=(),
        name=None,
        extra_env=None,
    ):
        self.calls.append(
            {
                "command": command,
                "llm_key": llm_key,
                "labels": labels,
                "volumes": volumes,
                "name": name,
                "workspace": workspace,
                "extra_env": extra_env,
            }
        )
        return self.results.pop(0)


class _StubStore:
    """Just enough store for the OpenCode agent's model lookup."""

    def __init__(self, model: str | None = None) -> None:
        self.model = model

    async def get_agent_model(self, agent: str) -> str | None:
        return self.model


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        agents_dir=tmp_path / "agents",
        workspaces_dir=tmp_path / "workspaces",
        host_agents_dir=None,
    )


def _runtime(tmp_path: Path, keys: _StubKeys, sandbox: _StubSandbox) -> AgentRuntime:
    settings = _settings(tmp_path)
    return AgentRuntime(settings, keys=keys, sandbox=sandbox)


def _ok_result() -> SandboxResult:
    return SandboxResult(0, "", "", [])


async def test_open_creates_the_instance_and_reattaches(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))

    first = await runtime.open("run_1")
    assert first.instance_id == "run_1"
    assert first.session_id.startswith("ses_")

    meta_path = runtime.instance_dir("run_1") / "meta.json"
    assert meta_path.is_file()
    assert (runtime.instance_dir("run_1") / "session").is_dir()
    # The key file is backend-private.
    assert oct(meta_path.stat().st_mode & 0o777) == "0o600"

    second = await runtime.open("run_1")
    assert second.session_id == first.session_id
    # Reattaching must not mint a second key.
    assert len(keys.issued) == 1
    assert keys.issued[0][2] == "24h"  # the per-instance TTL
    # Session keys cover both agents' aliases and the runtime-switch namespace.
    assert keys.issued[0][3] == ["coder", "planner", "switch/*"]


async def test_send_mounts_the_session_and_labels_the_container(tmp_path: Path) -> None:
    keys = _StubKeys()
    sandbox = _StubSandbox(_settings(tmp_path), [_ok_result()])
    runtime = _runtime(tmp_path, keys, sandbox)
    handle = await runtime.open("run_1")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outcome = await runtime.send(
        handle, ["opencode", "run", "--session", handle.session_id], workspace
    )

    assert outcome.returncode == 0
    assert outcome.rate_limited is False
    call = sandbox.calls[0]
    assert call["llm_key"] == "sk-run_1-1"
    assert call["labels"] == {
        "openfactory.run": "run_1",
        "openfactory.instance": "run_1",
        "openfactory.role": "agent",
    }
    assert call["volumes"] == [
        (str(runtime.session_dir("run_1").resolve()), SESSION_MOUNT)
    ]
    # OpenCode finds its session store through XDG_DATA_HOME; the mount is at
    # a top-level path so ~/.local stays creatable by the sandbox user.
    assert call["extra_env"] == {"XDG_DATA_HOME": SESSION_MOUNT}
    assert call["name"].startswith("openfactory-job-run_1-s1")


async def test_send_remints_an_expiring_key(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))
    handle = await runtime.open("run_1")

    # Simulate a run paused on a human interrupt past the key's TTL.
    meta_path = runtime.instance_dir("run_1") / "meta.json"
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    payload["key_expires_at"] = (
        datetime.now(UTC) - timedelta(hours=1)
    ).isoformat()
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    sandbox = _StubSandbox(_settings(tmp_path), [_ok_result()])
    runtime.sandbox = sandbox
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    await runtime.send(handle, ["true"], workspace)

    assert len(keys.issued) == 2
    assert sandbox.calls[0]["llm_key"] == "sk-run_1-2"


async def test_send_retries_once_on_an_auth_failure(tmp_path: Path) -> None:
    keys = _StubKeys()
    auth_error = SandboxResult(
        1,
        '{"type":"error","error":{"message":"litellm.AuthenticationError: Invalid credential"}}',
        "",
        [],
    )
    sandbox = _StubSandbox(_settings(tmp_path), [auth_error, _ok_result()])
    runtime = _runtime(tmp_path, keys, sandbox)
    handle = await runtime.open("run_1")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outcome = await runtime.send(handle, ["true"], workspace)

    assert outcome.returncode == 0
    assert len(sandbox.calls) == 2
    assert len(keys.issued) == 2
    # The retried send carries the freshly minted key.
    assert sandbox.calls[1]["llm_key"] == "sk-run_1-2"


async def test_send_classifies_rate_limits(tmp_path: Path) -> None:
    keys = _StubKeys()
    rate_limited = SandboxResult(
        1,
        '{"type":"error","error":{"message":"litellm.RateLimitError: 429 rate limit exceeded"}}',
        "",
        [],
    )
    sandbox = _StubSandbox(_settings(tmp_path), [rate_limited])
    runtime = _runtime(tmp_path, keys, sandbox)
    handle = await runtime.open("run_1")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outcome = await runtime.send(handle, ["true"], workspace)

    assert outcome.rate_limited is True
    assert looks_rate_limited("Error 429: Rate limit reached")
    assert looks_rate_limited("quota exceeded for this key")
    assert not looks_rate_limited("SyntaxError: invalid syntax")
    assert looks_like_auth_failure("401 Unauthorized: invalid credential")
    assert not looks_like_auth_failure("429 rate limit (not an auth problem)")


async def test_send_without_an_instance_fails_clearly(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))

    with pytest.raises(Exception, match="missing"):
        await runtime.send(
            AgentHandle(instance_id="run_gone", session_id="ses_x"),
            ["true"],
            tmp_path,
        )


async def test_close_revokes_the_key_and_deletes_the_instance(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))
    handle = await runtime.open("run_1")

    await runtime.close(handle)

    assert keys.revoked == ["sk-run_1-1"]
    assert not runtime.instance_dir("run_1").exists()
    # Closing is idempotent.
    await runtime.close(handle)
    assert keys.revoked == ["sk-run_1-1"]


async def test_reconcile_closes_orphans_but_keeps_resumable_sessions(
    tmp_path: Path,
) -> None:
    from openfactory.agents.runtime import reconcile_instances
    from openfactory.models import RunCreate, RunStatus
    from openfactory.store import Store

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        agents_dir=tmp_path / "agents",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    done = await store.create_run(RunCreate(task="finished"))
    paused = await store.create_run(RunCreate(task="paused"))
    await store.finish_run(done.id, RunStatus.SUCCEEDED)
    await store.update_run(paused.id, status=RunStatus.NEEDS_INPUT)

    runtime = AgentRuntime(settings)
    for run_id in (done.id, paused.id):
        await runtime.open(run_id)
    # A garbage directory with no run and no meta is an orphan too.
    garbage = settings.agents_dir / "run_nobody"
    (garbage / "session").mkdir(parents=True)

    closed = await reconcile_instances(settings, store)

    assert closed == [done.id, "run_nobody"]
    assert not runtime.instance_dir(done.id).exists()
    # Sessions of runs that can still resume are kept on disk.
    assert runtime.instance_dir(paused.id).is_dir()


async def test_agent_send_continues_the_session_and_parses_the_result(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Fixed it."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"fixed","changed_files":["a.py"]}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings)
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report='Check "lint" failed:\nE501',
        workspace=workspace,
        repo_context="Files:",
        emit=_quiet,
        run_id="run_1",
    )

    assert result.status == "done"
    assert result.summary == "fixed"
    assert result.changed_files == ["a.py"]
    command = sandbox.calls[0]["command"]
    assert "--session" in command
    assert handle.session_id in command
    # The fix prompt is what continues the session.
    assert "E501" in command[-1]

    # A rate-limited send maps to the structured status.
    sandbox.results.append(
        SandboxResult(
            1,
            '{"type":"error","error":{"message":"429 rate limit"}}',
            "",
            [],
        )
    )
    limited = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert limited.status == "rate_limited"


async def _quiet(*args, **kwargs) -> None:
    return None
