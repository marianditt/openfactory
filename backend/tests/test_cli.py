from __future__ import annotations

import io
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from openfactory import cli


def _run_init(
    monkeypatch: pytest.MonkeyPatch,
    target: Path,
    args: list[str],
    answers: str,
    env: dict[str, str] | None = None,
    *,
    model_check: cli._Check | None = None,
    github_check: cli._Check | None = None,
    model_ids: list[str] | None = None,
    fetch: Callable[..., list[str]] | None = None,
) -> str:
    """Run `openfactory init` and return everything printed to the CLI console."""
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(cli, "_interactive", lambda: False)

    def default_fetch(*_args: object, **_kwargs: object) -> list[str]:
        return list(model_ids or ["claude-haiku-5-5", "glm-5.3-flash", "kimi-k3"])

    monkeypatch.setattr(cli, "_fetch_model_ids", fetch or default_fetch)
    if model_check is not None:
        monkeypatch.setattr(cli, "_verify_model", lambda *a, **k: model_check)
    else:
        monkeypatch.setattr(
            cli, "_verify_model", lambda *a, **k: cli._Check("ok", "stubbed model")
        )
    if github_check is not None:
        monkeypatch.setattr(cli, "_verify_github", lambda *a, **k: github_check)
    else:
        monkeypatch.setattr(
            cli, "_verify_github", lambda *a, **k: cli._Check("ok", "stubbed github")
        )
    for name in (
        "OPENCODE_API_KEY",
        "OPENFACTORY_OPENAI_API_KEY",
        "OPENFACTORY_GITHUB_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    for key, value in (env or {}).items():
        monkeypatch.setenv(key, value)
    result = CliRunner().invoke(
        cli.app,
        ["init", "--directory", str(target), "--force", *args],
        input=answers,
    )
    assert result.exit_code == 0, result.output
    return buffer.getvalue()


def test_init_requires_an_opencode_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n2\n\nsk-test\n1\n2\n\n\n1\n1\n")

    assert "OpenCode API key is required" in output
    assert "connector: opencode-zen" in (
        target / ".openfactory" / "openfactory.yaml"
    ).read_text(encoding="utf-8")
    assert "sk-test" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")


def test_init_requires_a_github_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_github_repo_from_git", lambda cwd: "acme/widgets")
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n1\nsk-test\n1\n1\n1\n1\n\n\nghp-x\n1\n\n\n1\n1\n")

    assert "GitHub token (Contents + Pull requests) is required" in output
    assert "ghp-x" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "default: acme/widgets" in manifest


def test_select_model_pages_through_and_wraps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    models = [f"model-{i:02d}" for i in range(25)]
    calls: list[list[cli._Choice]] = []

    def fake_select(prompt: str, choices: list[cli._Choice], default: str | None = None) -> str:
        calls.append(choices)
        if len(calls) > 3:
            # Pages 1-3 asked for more; the wrap shows page 1 again. Pick from it.
            return choices[0].value
        return "__more__"

    monkeypatch.setattr(cli, "_select", fake_select)
    result = cli._select_model("Coder model", models, "model-00")

    assert result == "model-00"
    assert len(calls) == 4  # three pages, then wraps back to the first one
    assert calls[0][0].value == "model-00"
    assert calls[0][0].hint == "recommended"
    assert calls[0][-1].value == "__more__"
    assert calls[0][-1].label == "show more..."
    assert calls[2][-1].label == "start over..."
    # The wrap returns to the first page, where a model can be picked.
    assert calls[3][0].value == "model-00"
    assert calls[3][-1].value == "__more__"


def test_select_model_short_list_has_no_paging(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[cli._Choice]] = []

    def fake_select(prompt: str, choices: list[cli._Choice], default: str | None = None) -> str:
        calls.append(choices)
        return default or ""

    monkeypatch.setattr(cli, "_select", fake_select)
    assert cli._select_model("Coder model", ["a", "b"], "b") == "b"
    assert all(choice.value != "__more__" for choice in calls[0])


def test_fallback_presets_include_free_models() -> None:
    # Free models such as Big Pickle are ordinary models once a key is set.
    # The fallback lists used when /models is unreachable must offer them too.
    assert "big-pickle" in cli._CODER_PRESETS["opencode-zen"]
    assert "deepseek-v4.1-flash-free" in cli._CODER_PRESETS["opencode-zen"]
    assert "subq-savant-1.4-free" in cli._CODER_PRESETS["opencode-go"]
    assert "iceman-contributor-free" in cli._CODER_PRESETS["opencode-go"]


def test_init_explains_where_to_get_opencode_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n1\nsk-test\n1\n2\n\n\n1\n1\n")

    assert "https://opencode.ai/console" in output
    assert "Personal API keys" in output
    assert "OPENCODE_API_KEY" in output
    assert "sk-test" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: opencode-go" in manifest
    assert "https://opencode.ai/inference/go/openai/v1" in manifest


def test_init_lists_every_free_model_once_the_key_is_known(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A first run has no key yet, so the wizard must ask for the OpenCode key
    # BEFORE listing models: only an authenticated /models call returns the
    # full catalog, and the free models (Big Pickle, ...) live there — not in
    # the small preset fallback.
    seen: dict[str, object] = {}

    def fake_fetch(
        base_url: str, key: str | None = None, *, session_id: str | None = None
    ) -> list[str]:
        seen["base"] = base_url
        seen["key"] = key
        seen["session_id"] = session_id
        return ["big-pickle", "claude-opus-5", "deepseek-v4.1-flash-free", "glm-5.3"]

    target = tmp_path / "project"
    output = _run_init(
        monkeypatch,
        target,
        [],
        "\n2\nsk-test\n2\n2\n\n\n1\n1\n",
        fetch=fake_fetch,
    )

    # The listing ran with the just-entered key, so every offered model — free
    # ones included — was selectable.
    assert seen["key"] == "sk-test"
    assert "big-pickle" in output
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "zen_coder_model: big-pickle" in manifest
    env = (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_ZEN_CODER_MODEL=big-pickle" in env


def test_init_explains_where_to_get_openai_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n3\n2\nsk-test\n1\n2\n\n\n1\n1\n")

    assert "platform.openai.com/api-keys" in output
    assert "OPENFACTORY_OPENAI_API_KEY" in output
    assert "sk-test" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")


def test_init_records_entered_key_when_env_var_is_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(
        monkeypatch,
        target,
        [],
        "\n1\nsk-entered\n1\n2\n\n\n1\n1\n",
        env={"OPENCODE_API_KEY": ""},
    )

    assert "sk-entered" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")


def test_init_can_use_local_ollama_without_a_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_ollama_models", lambda: ["qwen2.5-coder:7b"])
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n3\n1\n1\n2\n\n\n1\n1\n")

    env = (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_OPENAI_API_KEY=not-needed" in env
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: openai-compatible" in manifest
    assert "fake" not in manifest
    assert "http://localhost:11434/v1" in manifest
    assert "qwen2.5-coder:7b" in manifest


def test_init_explains_where_to_get_github_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_github_repo_from_git", lambda cwd: "acme/widgets")
    monkeypatch.setattr(cli, "_current_branch", lambda cwd: "main")
    target = tmp_path / "project"
    output = _run_init(
        monkeypatch, target, [], "\n1\nsk-x\n1\n1\n1\n1\nghp-test\n1\n\n\n1\n1\n"
    )

    assert "Fine-grained tokens" in output
    assert "Metadata read" in output
    assert "OPENFACTORY_GITHUB_TOKEN" in output
    assert "ghp-test" in (target / ".openfactory" / ".env").read_text(encoding="utf-8")
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: github" in manifest
    assert "default: acme/widgets" in manifest


def test_init_never_offers_demo_or_fixture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(monkeypatch, target, [], "\n1\nsk-x\n1\n2\n\n\n1\n1\n")

    lowered = output.lower()
    assert "demo agent" not in lowered
    assert "demo repository" not in lowered
    assert "fixture" not in lowered


def test_init_continues_when_a_check_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    output = _run_init(
        monkeypatch,
        target,
        [],
        "\n1\nsk-x\n1\n2\n\n\n1\n1\n",
        model_check=cli._Check("fail", "unreachable"),
    )

    assert "not verified" in output
    manifest = (target / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "connector: opencode-go" in manifest


def test_init_writes_stack_files_under_openfactory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n1\nsk-x\n1\n2\n\n\n1\n1\n")

    state = target / ".openfactory"
    assert (state / "openfactory.yaml").is_file()
    assert (state / ".env").is_file()
    assert (state / "docker" / "litellm" / "config.yaml").is_file()
    assert (state / "openfactory_plugins" / "README.md").is_file()
    assert (state / "compose.yaml").is_file()
    assert not (target / "compose.yaml").exists()
    assert not (target / "docker").exists()
    assert not (target / "openfactory_plugins").exists()


def test_state_dir_writable_probe(tmp_path: Path) -> None:
    assert cli._state_dir_writable(tmp_path / "fresh") is True

    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0o555)
    try:
        assert cli._state_dir_writable(locked) is False
    finally:
        locked.chmod(0o755)


def test_ensure_state_dir_precreates_bind_paths(tmp_path: Path) -> None:
    cli._ensure_state_dir(tmp_path)
    # Docker auto-creates missing bind-mount paths as root; OpenFactory must
    # own them first.
    assert (tmp_path / ".openfactory" / "data" / "postgres").is_dir()


def test_ensure_state_dir_exits_with_guidance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path / ".openfactory"
    locked.mkdir()
    locked.chmod(0o555)
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    try:
        with pytest.raises(typer.Exit) as exit_info:
            cli._ensure_state_dir(tmp_path)
        assert exit_info.value.exit_code == 1
        assert "sudo chown" in buffer.getvalue()
    finally:
        locked.chmod(0o755)


def test_reset_reports_undeletable_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / ".openfactory"
    (state / "data").mkdir(parents=True)
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    state.chmod(0o555)
    monkeypatch.chdir(tmp_path)
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    try:
        with pytest.raises(typer.Exit) as exit_info:
            cli.reset(force=True)
        assert exit_info.value.exit_code == 1
        assert "sudo rm -rf .openfactory" in buffer.getvalue()
    finally:
        state.chmod(0o755)


def test_up_refreshes_the_generated_compose_stack(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = tmp_path / "checkout"
    (source / "backend").mkdir(parents=True)
    (source / "backend" / "Dockerfile").write_text("", encoding="utf-8")
    (source / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    target = tmp_path / "project"
    state = target / ".openfactory"
    state.mkdir(parents=True)
    (state / "compose.yaml").write_text("services: {stale: {}}\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_stack_root", lambda: source)

    assert cli._ensure_stack_files(target) == source
    assert (state / "compose.yaml").read_text(encoding="utf-8") == "services: {}\n"


def test_reset_removes_generated_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n1\nsk-x\n1\n2\n\n\n1\n1\n")
    state = target / ".openfactory"
    (state / "data").mkdir(parents=True, exist_ok=True)
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    monkeypatch.chdir(target)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))

    result = CliRunner().invoke(cli.app, ["reset", "--force"])

    assert result.exit_code == 0
    assert not state.exists()


def test_reset_can_keep_runtime_data(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "project"
    _run_init(monkeypatch, target, [], "\n1\nsk-x\n1\n2\n\n\n1\n1\n")
    state = target / ".openfactory"
    (state / "data").mkdir(parents=True, exist_ok=True)
    (state / "data" / "run.db").write_text("data", encoding="utf-8")
    monkeypatch.chdir(target)
    monkeypatch.setattr(cli, "console", Console(file=io.StringIO(), width=100))

    result = CliRunner().invoke(cli.app, ["reset", "--force", "--keep-data"])

    assert result.exit_code == 0
    assert (state / "data" / "run.db").is_file()
    assert not (state / "openfactory.yaml").exists()
    assert not (state / ".env").exists()


class _FakeClient:
    def __init__(self, responses: dict[str, httpx.Response]) -> None:
        self.responses = responses

    def __enter__(self) -> _FakeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def get(self, url: str, **kwargs: object) -> httpx.Response:
        response = self.responses[url]
        # httpx >= 0.28 requires a request on the response for raise_for_status;
        # canned responses do not get one otherwise.
        response.request = httpx.Request("GET", url)
        return response

    def post(self, url: str, **kwargs: object) -> httpx.Response:
        response = self.responses[url]
        response.request = httpx.Request("POST", url)
        return response


def test_verify_model_reports_free_quota_as_a_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://opencode.test/models": httpx.Response(
            200, json={"data": [{"id": "big-pickle"}]}
        ),
        "https://opencode.test/chat/completions": httpx.Response(
            429, json={"error": {"message": "free usage limit reached"}}
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_model("https://opencode.test", "big-pickle")

    assert check.level == "warn"
    assert check.ok is True
    assert "free usage limit" in check.detail
    assert "big-pickle" in check.models


def test_verify_model_rejects_an_unknown_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://opencode.test/models": httpx.Response(
            200, json={"data": [{"id": "other-model"}]}
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_model("https://opencode.test", "big-pickle")

    assert check.level == "fail"
    assert "not offered" in check.detail


def test_fetch_model_ids_lists_and_sorts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://opencode.test/models": httpx.Response(
            200, json={"data": [{"id": "kimi-k3"}, {"id": "glm-5.3-flash"}, {"id": "kimi-k3"}]}
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    assert cli._fetch_model_ids("https://opencode.test") == ["glm-5.3-flash", "kimi-k3"]


def test_fetch_model_ids_is_silent_on_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://opencode.test/models": httpx.Response(500, json={}),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    assert cli._fetch_model_ids("https://opencode.test", "sk-x") == []


def _cancel_responses(
    monkeypatch: pytest.MonkeyPatch, responses: dict[str, httpx.Response]
) -> io.StringIO:
    """Point the CLI's HTTP client at canned responses and capture its output."""
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))
    return buffer


def test_cancel_command_targets_every_active_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {
        f"{base}/api/runs": httpx.Response(
            200,
            json=[
                {"id": "run_a", "status": "running"},
                {"id": "run_b", "status": "needs_input"},
                {"id": "run_c", "status": "succeeded"},
            ],
        ),
        f"{base}/api/runs/run_a/cancel": httpx.Response(
            202, json={"id": "run_a", "status": "running", "cancel_requested": True}
        ),
        f"{base}/api/runs/run_b/cancel": httpx.Response(
            202, json={"id": "run_b", "status": "cancelled", "cancel_requested": False}
        ),
    }
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel"])

    assert result.exit_code == 0
    output = buffer.getvalue()
    assert "stopping" in output
    assert "run_a" in output
    assert "run_b — cancelled" in output
    # The finished run is never asked to stop: the fake client raises on any
    # URL it was not given, and a run_c cancellation was not.
    assert "run_c" not in output


def test_cancel_command_with_no_active_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {f"{base}/api/runs": httpx.Response(200, json=[])}
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel"])

    assert result.exit_code == 0
    assert "No active runs" in buffer.getvalue()


def test_cancel_command_reports_an_immediate_cancel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {
        f"{base}/api/runs/run_a/cancel": httpx.Response(
            202, json={"id": "run_a", "status": "cancelled", "cancel_requested": False}
        )
    }
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel", "run_a"])

    assert result.exit_code == 0
    assert "run_a — cancelled" in buffer.getvalue()


def test_cancel_command_fails_on_an_unknown_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    base = "http://127.0.0.1:8000"
    responses = {
        f"{base}/api/runs/run_missing/cancel": httpx.Response(
            404, json={"detail": "run not found"}
        )
    }
    buffer = _cancel_responses(monkeypatch, responses)

    result = CliRunner().invoke(cli.app, ["cancel", "run_missing"])

    assert result.exit_code == 1
    assert "was not found" in buffer.getvalue()


def test_cancel_command_requires_the_backend(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))

    class _UnreachableClient:
        def __enter__(self) -> _UnreachableClient:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def get(self, url: str, **kwargs: object) -> httpx.Response:
            raise httpx.ConnectError("backend down", request=httpx.Request("GET", url))

    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _UnreachableClient())

    result = CliRunner().invoke(cli.app, ["cancel"])

    assert result.exit_code == 1
    assert "could not reach the backend" in buffer.getvalue()


def test_init_non_interactive_requires_both_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("OPENCODE_API_KEY", "OPENFACTORY_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)

    missing_key = CliRunner().invoke(
        cli.app, ["init", "--directory", str(tmp_path), "--yes", "--no-verify"]
    )
    assert missing_key.exit_code == 1
    assert "OpenCode API key is required" in missing_key.output

    monkeypatch.setenv("OPENCODE_API_KEY", "sk-x")
    missing_token = CliRunner().invoke(
        cli.app,
        ["init", "--directory", str(tmp_path), "--yes", "--no-verify", "--repo", "acme/widgets"],
    )
    assert missing_token.exit_code == 1
    assert "A GitHub token is required" in missing_token.output
    assert not (tmp_path / ".openfactory" / "openfactory.yaml").exists()

    monkeypatch.setenv("OPENFACTORY_GITHUB_TOKEN", "ghp-x")
    complete = CliRunner().invoke(
        cli.app,
        ["init", "--directory", str(tmp_path), "--yes", "--no-verify", "--repo", "acme/widgets"],
    )
    assert complete.exit_code == 0, complete.output
    manifest = (tmp_path / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "default: acme/widgets" in manifest


def test_init_non_interactive_accepts_a_free_coder_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # `--yes` has no wizard to page through, so a model id — paid or free —
    # must be passable directly.
    for name in ("OPENCODE_API_KEY", "OPENFACTORY_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-x")
    monkeypatch.setenv("OPENFACTORY_GITHUB_TOKEN", "ghp-x")

    result = CliRunner().invoke(
        cli.app,
        [
            "init",
            "--directory",
            str(tmp_path),
            "--yes",
            "--no-verify",
            "--repo",
            "acme/widgets",
            "--coder-model",
            "big-pickle",
        ],
    )

    assert result.exit_code == 0, result.output
    manifest = (tmp_path / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "zen_coder_model: big-pickle" in manifest
    env = (tmp_path / ".openfactory" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_ZEN_CODER_MODEL=big-pickle" in env
    gateway = (tmp_path / ".openfactory" / "docker" / "litellm" / "config.yaml").read_text(
        encoding="utf-8"
    )
    assert "big-pickle" in gateway


def test_init_configures_the_checks_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("OPENCODE_API_KEY", "OPENFACTORY_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-x")
    monkeypatch.setenv("OPENFACTORY_GITHUB_TOKEN", "ghp-x")
    base = ["init", "--directory", str(tmp_path), "--yes", "--no-verify", "--repo", "acme/widgets"]

    # Without the option the gate stays off: nothing runs before commit/push.
    plain = CliRunner().invoke(cli.app, base)
    assert plain.exit_code == 0, plain.output
    manifest = (tmp_path / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "auto: false" in manifest
    assert "ruff check ." not in manifest
    env = (tmp_path / ".openfactory" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_CHECKS_AUTO=0" in env
    assert "OPENFACTORY_CHECKS=" not in env

    # With a command it becomes the named "static" precommit check.
    gated = CliRunner().invoke(
        cli.app, [*base, "--force", "--static-check-command", "ruff check ."]
    )
    assert gated.exit_code == 0, gated.output
    manifest = (tmp_path / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "auto: false" in manifest
    assert "command: ruff check ." in manifest
    assert "name: static" in manifest
    env = (tmp_path / ".openfactory" / ".env").read_text(encoding="utf-8")
    assert "OPENFACTORY_CHECKS_AUTO=0" in env
    assert "OPENFACTORY_CHECKS_ATTEMPTS=3" in env
    # The named list is rendered as one JSON line for pydantic-settings.
    assert '"name": "static"' in env
    assert '"command": "ruff check ."' in env


def test_init_renders_the_builder_skill(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("OPENCODE_API_KEY", "OPENFACTORY_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENCODE_API_KEY", "sk-x")
    monkeypatch.setenv("OPENFACTORY_GITHUB_TOKEN", "ghp-x")
    result = CliRunner().invoke(
        cli.app,
        ["init", "--directory", str(tmp_path), "--yes", "--no-verify", "--repo", "acme/widgets"],
    )
    assert result.exit_code == 0, result.output

    # The manifest carries the per-agent subsettings with the skill inline,
    # rendered as an editable literal block.
    manifest = (tmp_path / ".openfactory" / "openfactory.yaml").read_text(encoding="utf-8")
    assert "agents:" in manifest
    assert "builder:" in manifest
    assert "skill: |" in manifest
    assert "You are an agent operating inside **OpenFactory**" in manifest
    assert "Do **not** run static checks" in manifest

    # The rendered artifact is what the backend injects.
    skill = (tmp_path / ".openfactory" / "skills" / "builder" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "OpenFactory conventions" in skill
    assert "check_report" in skill
    assert "<check_report>" in skill


def test_render_agent_skills_writes_custom_skills(tmp_path: Path) -> None:
    from openfactory.manifest import AgentConfig, Manifest

    manifest = Manifest(
        agents={
            "builder": AgentConfig(skill="# Be terse\n\nDo the task.\n"),
            "reviewer": AgentConfig(skill="# Reviewer skill\n\nBe strict.\n"),
        }
    )

    written = cli._render_agent_skills(manifest, tmp_path)

    assert [path.relative_to(tmp_path).as_posix() for path in written] == [
        ".openfactory/skills/builder/SKILL.md",
        ".openfactory/skills/reviewer/SKILL.md",
    ]
    builder = (tmp_path / ".openfactory" / "skills" / "builder" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert builder.startswith("# Be terse")
    assert builder.endswith("\n")


def test_compose_base_reads_the_generated_env_file(tmp_path: Path) -> None:
    state = tmp_path / ".openfactory"
    state.mkdir()
    (state / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    assert "--env-file" not in cli._compose_base(tmp_path)

    (state / ".env").write_text("X=1\n", encoding="utf-8")
    base = cli._compose_base(tmp_path)
    assert "--env-file" in base
    assert str(state / ".env") in base


def test_verify_gateway_reports_a_broken_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "http://localhost:4000/v1/chat/completions": httpx.Response(200, json={}),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))
    level, detail = cli._verify_gateway("http://localhost:4000", "master", "coder")
    assert level == "ok"
    assert "answered" in detail

    responses = {
        "http://localhost:4000/v1/chat/completions": httpx.Response(
            401,
            json={"error": {"message": "The api_key client option must be set"}},
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))
    level, detail = cli._verify_gateway("http://localhost:4000", "", "coder")
    assert level == "fail"
    assert "api_key client option" in detail


def test_verify_github_requires_push_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://api.github.test/user": httpx.Response(200, json={"login": "acme"}),
        "https://api.github.test/repos/acme/widgets": httpx.Response(
            200,
            json={"private": True, "permissions": {"pull": True, "push": False}},
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_github(
        "acme/widgets", "token", api_url="https://api.github.test"
    )

    assert check.level == "fail"
    assert "cannot push" in check.detail


def test_verify_github_accepts_a_pushable_repository(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    responses = {
        "https://api.github.test/user": httpx.Response(200, json={"login": "acme"}),
        "https://api.github.test/repos/acme/widgets": httpx.Response(
            200,
            json={"private": False, "permissions": {"pull": True, "push": True}},
        ),
    }
    monkeypatch.setattr(cli.httpx, "Client", lambda **kwargs: _FakeClient(responses))

    check = cli._verify_github(
        "acme/widgets", "token", api_url="https://api.github.test"
    )

    assert check.level == "ok"
    assert "can push" in check.detail


def test_up_explains_stale_registry_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    buffer = io.StringIO()
    monkeypatch.setattr(cli, "console", Console(file=buffer, width=100))
    monkeypatch.setattr(
        cli, "_registry_images", lambda cwd, env: ["ghcr.io/berriai/litellm:main-stable"]
    )
    monkeypatch.setattr(cli, "_local_image_exists", lambda image: False)
    monkeypatch.setattr(cli, "_registry_denies", lambda image: True)

    with pytest.raises(typer.Exit):
        cli._preflight_registry(tmp_path, {})

    output = buffer.getvalue()
    assert "Docker registry access denied" in output
    assert "docker logout ghcr.io" in output
    assert "docker login ghcr.io" in output


def test_up_preflight_skips_cached_images(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(cli, "_registry_images", lambda cwd, env: ["ghcr.io/acme/tool:1"])
    monkeypatch.setattr(cli, "_local_image_exists", lambda image: True)
    monkeypatch.setattr(
        cli, "_registry_denies", lambda image: pytest.fail("should not hit the registry")
    )

    cli._preflight_registry(tmp_path, {})
