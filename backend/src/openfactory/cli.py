"""`openfactory` CLI: guided setup, stack lifecycle, diagnostics, scaffolds.

The CLI wraps Docker Compose so a new user can go from nothing to a running
factory, and it renders the LiteLLM gateway config from a connector + manifest.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import httpx
import questionary
import typer
from rich.console import Console
from rich.panel import Panel
from rich.rule import Rule
from rich.table import Table

from . import __version__
from .config import get_settings
from .connectors.github import GitHubError, parse_repo_ref
from .connectors.models import (
    available_model_connectors,
    connector_requires_key,
    render_litellm_config,
)
from .connectors.plugins import load_plugins
from .connectors.repos import available_repo_providers
from .manifest import (
    AgentConfig,
    ChecksConfig,
    Manifest,
    ModelsConfig,
    PluginsConfig,
    ProjectConfig,
    RepositoryConfig,
    RuntimeConfig,
    SandboxConfig,
    load_manifest,
    save_manifest,
    write_env,
)
from .models import CheckSpec
from .opencode.bundle import DEFAULT_BUILDER_SKILL
from .paths import (
    COMPOSE_PATH,
    DATA_PATH,
    ENV_PATH,
    GATEWAY_PATH,
    MANIFEST_PATH,
    PLUGINS_PATH,
    SKILLS_PATH,
    STATE_DIR,
    STATE_DIR_NAME,
)
from .scaffold import (
    PLUGIN_README,
    model_connector_template,
    python_name,
    repo_connector_template,
)

app = typer.Typer(
    name="openfactory",
    help="OpenFactory — an operating system for agentic software development.",
    no_args_is_help=True,
)
models_app = typer.Typer(
    name="models", help="Inspect and render model connectors.", no_args_is_help=True
)
add_app = typer.Typer(name="add", help="Scaffold connectors and extensions.", no_args_is_help=True)
app.add_typer(models_app)
app.add_typer(add_app)

console = Console()
MANIFEST = MANIFEST_PATH


# ── helpers ──────────────────────────────────────────────────────────────────


def _require_binary(name: str) -> str:
    found = shutil.which(name)
    if not found:
        console.print(f"[red]{name} was not found on PATH.[/red]")
        raise typer.Exit(1)
    return found


def _compose_base(cwd: Path | None = None) -> list[str]:
    """Compose invocation rooted at the project, using the generated stack file.

    ``--env-file`` makes ``${VAR}`` interpolations inside the Compose file
    resolve from the generated secrets file. Without it, Compose only reads
    the invoking shell (and a root ``.env`` if one exists), so ``environment:``
    entries such as ``OPENCODE_API_KEY: ${OPENCODE_API_KEY:-}`` would override
    the service's ``env_file`` value with an empty string — the gateway would
    then authenticate with nothing.
    """
    project = (cwd or Path.cwd()).resolve()
    command = ["docker", "compose"]
    compose_file = project / COMPOSE_PATH
    if compose_file.is_file():
        command += ["-f", str(compose_file), "--project-directory", str(project)]
        env_file = project / ENV_PATH
        if env_file.is_file():
            command += ["--env-file", str(env_file)]
    return command


def _compose(
    args: list[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> int:
    _require_binary("docker")
    command = [*_compose_base(cwd), *args]
    try:
        completed = subprocess.run(
            command, cwd=cwd or Path.cwd(), check=False, env=env
        )
    except OSError as exc:
        console.print(f"[red]could not run docker compose: {exc}[/red]")
        raise typer.Exit(1) from exc
    if check and completed.returncode != 0:
        raise typer.Exit(completed.returncode)
    return completed.returncode


def _stack_root() -> Path | None:
    """Locate a checkout (or bundled assets) that contains the Compose stack."""
    for candidate in (Path.cwd(), Path(__file__).resolve().parents[3]):
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if (resolved / "compose.yaml").is_file() and (resolved / "backend" / "Dockerfile").is_file():
            return resolved
    return None


def _state_dir_writable(state: Path) -> bool:
    """True if new files can be created under the state directory."""
    if not state.exists():
        # Nothing there yet; init/up create it as the invoking user.
        return True
    try:
        probe = state / ".write-test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _ensure_state_dir(target: Path) -> Path:
    """Create the state directory tree as the invoking user, or exit with a fix.

    Docker creates missing bind-mount host paths as root. If Compose is brought
    up before OpenFactory creates `.openfactory/`, the directory (and
    `.openfactory/data`) ends up root-owned and every later write fails with a
    bare PermissionError. Create the tree here — before Docker ever sees it —
    and fail with actionable guidance when the directory is not writable.
    """
    state = target / STATE_DIR
    data = state / "data"
    for path in (state, data, data / "postgres", state / "skills"):
        try:
            path.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            break
    if not _state_dir_writable(state):
        console.print(
            f"[red]{STATE_DIR_NAME}/ exists but the current user cannot write "
            "to it.[/red] It is probably owned by root, which happens when "
            "Docker creates missing bind-mount paths. Fix it with one of:"
        )
        console.print(
            f"  [bold]sudo chown -R $(id -u):$(id -g) {STATE_DIR_NAME}[/bold]"
        )
        console.print(
            f"  [bold]sudo rm -rf {STATE_DIR_NAME}[/bold] [dim](then run "
            "openfactory init again)[/dim]"
        )
        raise typer.Exit(1)
    return state


def _ensure_stack_files(target: Path) -> Path | None:
    """Copy the current Compose stack into the project's `.openfactory/`."""
    root = _stack_root()
    if root is None:
        return None
    compose_file = target / COMPOSE_PATH
    compose_file.parent.mkdir(parents=True, exist_ok=True)
    # The generated file is managed state, not a user-editable copy. Refreshing
    # it on every init/up lets new Compose requirements reach existing projects.
    shutil.copy2(root / "compose.yaml", compose_file)
    return root


def _compose_env(manifest: Manifest, stack: Path | None) -> dict[str, str]:
    env = dict(os.environ)
    env["OPENFACTORY_PROJECT_NAME"] = (
        "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in manifest.project.name)
        .strip("-")
        .lower()
        or "openfactory"
    )
    if stack:
        env["OPENFACTORY_BACKEND_CONTEXT"] = str(stack / "backend")
        env["OPENFACTORY_COCKPIT_CONTEXT"] = str(stack / "cockpit")
    return env


def _registry_images(cwd: Path, env: dict[str, str]) -> list[str]:
    """List registry images referenced by the stack (built services excluded)."""
    try:
        completed = subprocess.run(
            [*_compose_base(cwd), "config", "--format", "json"],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if completed.returncode != 0:
        return []
    try:
        config = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return []
    images: list[str] = []
    for service in (config.get("services") or {}).values():
        if not isinstance(service, dict) or service.get("build"):
            continue
        image = service.get("image")
        if isinstance(image, str) and image:
            images.append(image)
    return list(dict.fromkeys(images))


def _local_image_exists(image: str) -> bool:
    try:
        completed = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    return completed.returncode == 0


def _registry_denies(image: str) -> bool:
    """Detect a stale registry login, which makes even public pulls fail."""
    try:
        completed = subprocess.run(
            ["docker", "manifest", "inspect", image],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    message = f"{completed.stdout}\n{completed.stderr}".lower()
    return completed.returncode != 0 and ("denied" in message or "unauthorized" in message)


def _preflight_registry(cwd: Path, env: dict[str, str]) -> None:
    """Catch stale Docker logins before Compose fails with a raw registry error."""
    for image in _registry_images(cwd, env):
        if _local_image_exists(image) or not _registry_denies(image):
            continue
        console.print(
            Panel.fit(
                f"[bold]{image}[/bold] could not be pulled because the registry "
                "denied access.\n\n"
                "This is usually a stale or expired [bold]ghcr.io[/bold] login, not a "
                "missing image: a bad credential makes ghcr deny even public images.\n\n"
                "Fix it with:\n"
                "  [bold]docker logout ghcr.io[/bold]\n"
                "  [bold]openfactory up[/bold]\n\n"
                "If you need private ghcr images, sign in again with a fresh token:\n"
                "  [bold]docker login ghcr.io[/bold]",
                title="Docker registry access denied",
                border_style="red",
            )
        )
        raise typer.Exit(1)


def _ensure_sandbox_image(manifest: Manifest, stack: Path | None) -> None:
    if stack is None:
        return
    image = manifest.sandbox.image
    inspect = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        text=True,
        check=False,
    )
    if inspect.returncode == 0:
        return
    context = stack / "docker" / "sandbox"
    if not (context / "Dockerfile").is_file():
        console.print(
            f"[yellow]sandbox image {image} is missing and no Dockerfile was found.[/yellow]"
        )
        return
    console.print(f"[dim]building sandbox image[/dim] {image}")
    completed = subprocess.run(
        ["docker", "build", "-t", image, str(context)],
        check=False,
    )
    if completed.returncode != 0:
        raise typer.Exit(completed.returncode)


def _render_gateway(manifest: Manifest, target: Path) -> Path:
    settings = manifest.settings()
    plugin_path = Path(manifest.plugins.path)
    if not plugin_path.is_absolute():
        settings = settings.model_copy(update={"plugin_path": target / plugin_path})
    load_plugins(settings)
    content = render_litellm_config(settings)
    output = target / GATEWAY_PATH
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    return output


def _render_agent_skills(manifest: Manifest, target: Path) -> list[Path]:
    """Write each agent's skill where the backend picks it up.

    Mirrors the gateway render: the manifest holds the source of truth
    (`agents.<name>.skill`), and this file is the runtime artifact the backend
    reads (mounted at /skills in Compose). Editing the file directly applies
    on the next run; editing the manifest requires re-running `up` or `init`.
    """
    written: list[Path] = []
    for name, config in manifest.agents.items():
        output = target / SKILLS_PATH / name / "SKILL.md"
        output.parent.mkdir(parents=True, exist_ok=True)
        content = config.skill
        if not content.endswith("\n"):
            content += "\n"
        output.write_text(content, encoding="utf-8")
        written.append(output)
    return written


def _read_env_file(path: Path) -> dict[str, str]:
    """Read simple KEY=VALUE lines so re-running init preserves existing secrets."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _note(lines: str | list[str]) -> None:
    """Print dim 'how to get this' guidance for the prompt that follows."""
    if isinstance(lines, str):
        lines = [lines]
    for line in lines:
        console.print(f"  [dim]{line}[/dim]")


def _section(title: str, subtitle: str = "") -> None:
    """Start a guided-setup section with a clear visual break."""
    console.print()
    console.print(Rule(f"[bold blue]{title}[/bold blue]", style="blue", align="left"))
    if subtitle:
        console.print(f"[dim]{subtitle}[/dim]")
    console.print()


@dataclass(frozen=True)
class _Choice:
    value: str
    label: str
    hint: str = ""


def _interactive() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def _select(prompt: str, choices: list[_Choice], default: str | None = None) -> str:
    """Pick a preset from a list, with arrow keys in a terminal."""
    default = default or choices[0].value
    if _interactive():
        answer = questionary.select(
            prompt,
            choices=[
                questionary.Choice(
                    title=choice.label + (f"  — {choice.hint}" if choice.hint else ""),
                    value=choice.value,
                )
                for choice in choices
            ],
            default=default,
            qmark="?",
            pointer="❯",
            instruction="(arrow keys, Enter to select)",
        ).ask()
        if answer is None:
            raise typer.Exit(1)
        return answer

    # Non-interactive terminals (CI, tests) get a numbered menu instead of
    # prompt_toolkit's full-screen UI.
    console.print(f"[bold]{prompt}[/bold]")
    table = Table(show_header=False, box=None, padding=(0, 1))
    table.add_column("#", style="cyan", no_wrap=True, width=3)
    table.add_column("Option", style="bold")
    table.add_column("", style="dim")
    for index, choice in enumerate(choices, start=1):
        table.add_row(str(index), choice.label, choice.hint)
    console.print(table)
    default_index = next(
        (i for i, choice in enumerate(choices, start=1) if choice.value == default), 1
    )
    answer = typer.prompt("Select", default=str(default_index)).strip()
    if answer.isdigit() and 1 <= int(answer) <= len(choices):
        return choices[int(answer) - 1].value
    if any(choice.value == answer for choice in choices):
        return answer
    console.print(f"[red]select 1-{len(choices)}[/red]")
    raise typer.Exit(1)


def _confirm(prompt: str, default: bool = True) -> bool:
    return (
        _select(
            prompt,
            [_Choice("yes", "Yes"), _Choice("no", "No")],
            default="yes" if default else "no",
        )
        == "yes"
    )


def _mask(value: str) -> str:
    return "***" if value else "(not set)"


def _prompt_secret(
    label: str,
    default: str = "",
    hints: str | list[str] | None = None,
    optional: bool = False,
    allow_reset: bool = True,
) -> str:
    """Prompt for a secret, masking values as ``***`` and allowing a reset.

    Existing values are never echoed. The user can keep them, or choose to paste
    a replacement (useful after rotating a key). Required secrets re-prompt
    until a value is entered; optional ones accept Enter to skip.
    """
    if hints:
        _note(hints)
    if default:
        console.print(f"{label}: [green]{_mask(default)}[/green] [dim](already set)[/dim]")
        if not allow_reset or _confirm(f"Keep the existing {label}?", default=True):
            return default
        if optional:
            console.print(f"[dim]Paste a new {label}, or leave blank to remove it.[/dim]")
        else:
            console.print(f"[dim]Paste a new {label}.[/dim]")
    suffix = " (optional, Enter to skip)" if optional else ""
    while True:
        value = typer.prompt(
            f"{label}{suffix}", hide_input=True, default="", show_default=False
        ).strip()
        if value:
            console.print(f"{label}: [green]{_mask(value)}[/green]")
            return value
        if optional:
            return value
        console.print(f"[red]{label} is required.[/red]")


def _git_output(*args: str, cwd: Path | None = None) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd or Path.cwd(),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    return result.stdout.strip() or None if result.returncode == 0 else None


def _github_repo_from_git(cwd: Path) -> str | None:
    """Read a GitHub owner/name from the current checkout's origin remote."""
    remote = _git_output("remote", "get-url", "origin", cwd=cwd)
    if not remote:
        return None
    for prefix in (
        "https://github.com/",
        "http://github.com/",
        "git@github.com:",
        "ssh://git@github.com/",
    ):
        if remote.startswith(prefix):
            repo = remote[len(prefix) :].strip("/")
            return repo[:-4] if repo.endswith(".git") else repo
    return None


def _current_branch(cwd: Path) -> str | None:
    return _git_output("rev-parse", "--abbrev-ref", "HEAD", cwd=cwd)


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _ollama_models() -> list[str]:
    try:
        response = httpx.get("http://localhost:11434/api/tags", timeout=1.0)
        if response.status_code == 200:
            models = response.json().get("models", [])
            return [model["name"] for model in models if model.get("name")]
    except (httpx.HTTPError, ValueError, KeyError):
        pass
    return []


def _health(base: str) -> dict | None:
    try:
        response = httpx.get(f"{base}/api/health", timeout=2.0)
        if response.status_code == 200:
            return response.json()
    except httpx.HTTPError:
        return None
    return None


# ── guided setup: presets, verification, and state ───────────────────────────

_OPENCODE_ZEN_URL = "https://opencode.ai/inference/openai/v1"
_OPENCODE_GO_URL = "https://opencode.ai/inference/go/openai/v1"
# Console routes and prompt-caches per conversation via this header; Go rejects
# chat requests without it. Kept in sync with connectors.models._SESSION_ID.
_OPENCODE_SESSION_ID = "ses_openfactory"

_MODEL_PRESETS: dict[str, dict[str, str]] = {
    "opencode-go": {
        "base": _OPENCODE_GO_URL,
        "coder": "kimi-k3",
    },
    "opencode-zen": {
        "base": _OPENCODE_ZEN_URL,
        "coder": "claude-opus-5",
    },
    "openai-compatible": {
        "base": "https://api.openai.com/v1",
        "coder": "gpt-4.1",
    },
}

# Fallbacks when an endpoint cannot list its models during setup. Free models
# (Big Pickle, DeepSeek V4.1 Flash Free, ...) are ordinary models on these
# listings and work with the same API key — only keyless access does not exist.
_CODER_PRESETS: dict[str, list[str]] = {
    "opencode-go": [
        "kimi-k3",
        "claude-haiku-5-5",
        "deepseek-v4-pro",
        "glm-5.3",
        "qwen3.8-max",
        "gpt-6-luna",
        "beam-contributor",
        "iceman-contributor-free",
        "muse-ember-1.1-free",
        "subq-savant-1.4-free",
    ],
    "opencode-zen": [
        "claude-opus-5",
        "claude-opus-4-8",
        "claude-haiku-5-5",
        "claude-haiku-4-5",
        "big-pickle",
        "deepseek-v4.1-flash-free",
        "mimo-v2.6-flash-free",
        "nemotron-3.5-lightning-free",
    ],
}

_CONNECTOR_LABELS = {
    "opencode-go": "OpenCode Go",
    "opencode-zen": "OpenCode Console (pay-as-you-go)",
    "openai-compatible": "OpenAI-compatible",
}


@dataclass(frozen=True)
class _Check:
    level: str  # ok | warn | fail
    detail: str
    models: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        # A warning still proves the endpoint is reachable, so setup may proceed.
        return self.level != "fail"


def _response_detail(response: httpx.Response) -> str:
    text = response.text.strip()
    try:
        payload = response.json()
    except ValueError:
        return text[:300] or response.reason_phrase
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or error.get("type") or text)[:300]
        if isinstance(error, str):
            return error[:300]
        return str(payload.get("message") or text)[:300]
    return text[:300]


def _verify_model(
    base_url: str,
    model: str,
    key: str | None = None,
    *,
    timeout: float = 45.0,
    session_id: str | None = None,
) -> _Check:
    """Strictly verify an OpenAI-compatible endpoint and one tiny completion."""
    base = base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if session_id:
        # Console recommends a stable session id; Go rejects requests without it.
        headers["x-opencode-session"] = session_id
    models: tuple[str, ...] = ()

    try:
        with httpx.Client(timeout=timeout) as client:
            listing = client.get(f"{base}/models", headers=headers)
            if listing.status_code in {401, 403}:
                return _Check("fail", f"the endpoint rejected the API key ({listing.status_code})")
            if listing.status_code == 200:
                try:
                    data = listing.json().get("data", [])
                    models = tuple(
                        str(item["id"]) for item in data if isinstance(item, dict) and item.get("id")
                    )
                except (ValueError, AttributeError):
                    models = ()
                if models and model not in models:
                    return _Check(
                        "fail",
                        f"model {model!r} is not offered by {base}",
                        models,
                    )

            completion = client.post(
                f"{base}/chat/completions",
                headers=headers,
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "Reply with OK"}],
                    "max_tokens": 8,
                },
            )
    except httpx.HTTPError as exc:
        return _Check("fail", f"could not reach {base}: {exc}", models)

    if completion.status_code == 200:
        return _Check("ok", f"{model} answered from {base}", models)

    detail = _response_detail(completion)
    if completion.status_code == 429:
        return _Check(
            "warn",
            f"{base} is reachable, but the free/rate limit is exhausted: {detail}",
            models,
        )
    if completion.status_code in {401, 403}:
        return _Check("fail", f"the endpoint rejected the API key: {detail}", models)
    return _Check("fail", f"{completion.status_code}: {detail}", models)


def _verify_gateway(base_url: str, master_key: str, alias: str) -> tuple[str, str]:
    """One tiny completion through the local LiteLLM gateway.

    The upstream model check proves the key works against the provider; this
    proves the running stack actually hands that key to the gateway (env_file
    wiring, rendered config, and alias all in one request).
    """
    base = base_url.rstrip("/")
    try:
        with httpx.Client(timeout=20.0) as client:
            response = client.post(
                f"{base}/v1/chat/completions",
                headers={"Authorization": f"Bearer {master_key}"},
                json={
                    "model": alias,
                    "messages": [{"role": "user", "content": "Reply with OK"}],
                    "max_tokens": 8,
                },
            )
    except httpx.HTTPError as exc:
        return "warn", f"gateway not reachable at {base}: {exc} (is the stack up?)"
    if response.status_code == 200:
        return "ok", f"answered through {base}"
    detail = _response_detail(response)
    return "fail", f"{response.status_code} from the gateway: {detail}"


def _verify_github(
    repo: str,
    token: str | None,
    api_url: str = "https://api.github.com",
    *,
    timeout: float = 20.0,
) -> _Check:
    """Verify GitHub authentication, repository access, and push permission."""
    try:
        ref = parse_repo_ref(repo)
    except GitHubError as exc:
        return _Check("fail", str(exc))

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "openfactory",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    base = api_url.rstrip("/")
    try:
        with httpx.Client(timeout=timeout, headers=headers) as client:
            if token:
                who = client.get(f"{base}/user")
                if who.status_code in {401, 403}:
                    return _Check("fail", "GitHub rejected the token (401/403)")
                if who.status_code >= 400:
                    return _Check("fail", f"GitHub /user returned {who.status_code}")
            repository = client.get(f"{base}/repos/{ref.full_name}")
    except httpx.HTTPError as exc:
        return _Check("fail", f"could not reach {base}: {exc}")

    if repository.status_code == 404:
        return _Check(
            "fail",
            f"{ref.full_name} was not found, or the token cannot see it",
        )
    if repository.status_code >= 400:
        return _Check(
            "fail", f"GitHub returned {repository.status_code}: {_response_detail(repository)}"
        )

    if not token:
        return _Check(
            "warn",
            f"{ref.full_name} is reachable without a token, but push and pull requests need one",
        )

    try:
        payload = repository.json()
    except ValueError:
        payload = {}
    permissions = payload.get("permissions") if isinstance(payload, dict) else {}
    if isinstance(permissions, dict) and permissions.get("push") is False:
        return _Check(
            "fail",
            f"the token can read {ref.full_name} but cannot push or open pull requests",
        )
    private = "private" if isinstance(payload, dict) and payload.get("private") else "public"
    return _Check("ok", f"can push to {ref.full_name} ({private})")


def _handle_check(check: _Check, title: str) -> str:
    """Print a check result and, on failure, ask how to proceed.

    Returns ``ok``, ``retry``, ``edit``, or ``continue``. Failure never aborts
    setup automatically: the user can correct the value or continue knowingly.
    """
    styles = {"ok": "green", "warn": "yellow", "fail": "red"}
    labels = {"ok": "connected", "warn": "connected with a warning", "fail": "failed"}
    console.print(
        f"[{styles[check.level]}]{title}: {labels[check.level]}[/{styles[check.level]}] "
        f"[dim]{check.detail}[/dim]"
    )
    if check.models:
        preview = ", ".join(check.models[:6])
        if len(check.models) > 6:
            preview += ", …"
        console.print(f"  [dim]models: {preview}[/dim]")
    if check.ok:
        return "ok"
    if not _interactive():
        return "continue"
    return _select(
        f"{title} could not be verified. What next?",
        [
            _Choice("edit", "Change settings", "correct the value and check again"),
            _Choice("retry", "Try again", "run the same check again"),
            _Choice("continue", "Continue anyway", "keep a configuration that is not verified"),
        ],
        default="edit",
    )


@dataclass
class _SetupState:
    target: Path
    name: str
    existing: dict[str, str]
    model_connector: str = "opencode-zen"
    zen_base_url: str = _OPENCODE_ZEN_URL
    zen_coder_model: str = "claude-opus-5"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_coder_model: str = "gpt-4.1"
    model_key: str = ""
    model_label: str = ""
    model_verified: bool = False
    model_level: str = ""
    repo_connector: str = "github"
    repo: str | None = None
    branch: str | None = None
    pr_review: bool = True
    repo_label: str = "Configure a repository before running jobs"
    github_token: str = ""
    repo_verified: bool = False
    # Static checks gate (see `openfactory.checks`). Disabled by default: no
    # command, no discovery — nothing runs before commit and push.
    checks_enabled: bool = False
    checks_command: str = ""
    checks_auto: bool = False
    checks_attempts: int = 3
    # Per-agent subsettings. The builder's skill is injected into every
    # workspace; operators can customize it here or in the rendered file.
    builder_skill: str = DEFAULT_BUILDER_SKILL
    api_port: int = 8000
    cockpit_port: int = 5173
    sandbox_image: str = "openfactory-sandbox:dev"

    def secret(self, name: str) -> str:
        return os.getenv(name) or self.existing.get(name, "")

    @property
    def model_base(self) -> str:
        return self.zen_base_url if self.model_connector != "openai-compatible" else self.openai_base_url

    @property
    def coder_model(self) -> str:
        return (
            self.zen_coder_model
            if self.model_connector != "openai-compatible"
            else self.openai_coder_model
        )

    @property
    def model_key_for_check(self) -> str | None:
        if not connector_requires_key(self.model_connector):
            return None
        return self.model_key or None


def _model_label(state: _SetupState) -> str:
    label = _CONNECTOR_LABELS.get(state.model_connector, state.model_connector)
    return f"{state.coder_model} via {label}"


def _fetch_model_ids(
    base_url: str, key: str | None = None, *, session_id: str | None = None
) -> list[str]:
    """List model ids from an OpenAI-compatible ``/models`` endpoint.

    Returns an empty list on any failure; callers fall back to preset lists so
    setup never blocks on a listing problem.
    """
    base = base_url.rstrip("/")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if session_id:
        headers["x-opencode-session"] = session_id
    try:
        with httpx.Client(timeout=20.0) as client:
            response = client.get(f"{base}/models", headers=headers)
        if response.status_code != 200:
            return []
        items = response.json().get("data", [])
    except (httpx.HTTPError, ValueError):
        return []
    return sorted(
        {str(item["id"]) for item in items if isinstance(item, dict) and item.get("id")}
    )


_MODEL_PAGE_SIZE = 10


def _select_model(prompt: str, models: list[str], default: str) -> str:
    """Pick a model id from a list — paged, never free-typed.

    The recommended default is pinned to the first page. ``show more...``
    reveals the next page and wraps back to the start after the last one, so
    every offered model stays reachable without typing an id.
    """
    ordered = [default, *[model for model in models if model != default]]
    if len(ordered) <= _MODEL_PAGE_SIZE:
        return _select(
            prompt,
            [_Choice(model, model, "recommended" if model == default else "") for model in ordered],
            default=default,
        )

    start = 0
    while True:
        page = ordered[start : start + _MODEL_PAGE_SIZE]
        last_page = start + _MODEL_PAGE_SIZE >= len(ordered)
        choices = [
            _Choice(model, model, "recommended" if model == default else "")
            for model in page
        ]
        choices.append(
            _Choice("__more__", "start over..." if last_page else "show more...")
        )
        answer = _select(
            prompt, choices, default=default if default in page else page[0]
        )
        if answer != "__more__":
            return answer
        start = 0 if last_page else start + _MODEL_PAGE_SIZE


def _configure_model(state: _SetupState, *, verify: bool = True) -> None:
    while True:
        preset = _select(
            "Model setup",
            [
                _Choice("opencode-go", "OpenCode Go", "API key — subscription models"),
                _Choice("opencode-zen", "OpenCode Console", "API key — pay-as-you-go"),
                _Choice(
                    "openai-compatible",
                    "Local or OpenAI-compatible",
                    "Ollama, vLLM, any compatible URL",
                ),
            ],
            default=state.model_connector,
        )
        state.model_connector = preset

        if preset == "openai-compatible":
            _configure_openai_endpoint(state, verify=verify)
            return

        defaults = _MODEL_PRESETS[preset]
        state.zen_base_url = defaults["base"]
        # The key comes before the model choice: hosted endpoints answer the
        # /models listing only for an authenticated request, so the catalog —
        # on Console that includes free models such as Big Pickle — can be
        # paged through only once the key is known. Asking for the model first
        # would hide most of what the endpoint offers behind the small preset
        # fallback on a first run.
        _note(
            [
                "OpenCode Go and Console are hosted OpenAI-compatible endpoints.",
                "Go is included with a subscription; Console is pay-as-you-go.",
                "Each serves its own model catalog: Go does not include every Console model.",
                "Free Console models have a capped allowance; an exhausted quota returns 429.",
                "Go requires a session header; OpenFactory sends it automatically.",
            ]
        )
        state.model_key = _prompt_secret(
            "OpenCode API key",
            state.secret("OPENCODE_API_KEY"),
            hints=[
                "Sign in at https://opencode.ai/console and open the account menu (top right).",
                "Account -> Personal API keys -> Add API key.",
                "The same key works for Go and Console. Stored as OPENCODE_API_KEY in .openfactory/.env.",
            ],
        )
        available = _fetch_model_ids(
            state.zen_base_url,
            state.model_key or None,
            session_id=_OPENCODE_SESSION_ID,
        )
        if not available:
            available = _CODER_PRESETS[preset]
            _note(
                f"Could not list models from {state.zen_base_url}; "
                "showing built-in presets."
            )
        # A model pinned with `--coder-model` stays the recommended choice
        # when the catalog actually offers it.
        default_model = defaults["coder"]
        if state.zen_coder_model in available:
            default_model = state.zen_coder_model
        state.zen_coder_model = _select_model("Coder model", available, default_model)

        state.model_label = _model_label(state)
        console.print(f"[bold]Agent model:[/bold] {state.model_label}")
        if not verify:
            state.model_verified = False
            return

        check = _verify_model(
            state.model_base,
            state.coder_model,
            state.model_key_for_check,
            session_id=_OPENCODE_SESSION_ID,
        )
        action = _handle_check(check, f"Model · {state.coder_model}")
        if action in {"ok", "continue"}:
            state.model_verified = action == "ok"
            state.model_level = check.level if action == "ok" else "fail"
            return


def _configure_openai_endpoint(state: _SetupState, *, verify: bool = True) -> None:
    while True:
        endpoint = _select(
            "Endpoint",
            [
                _Choice("ollama", "Ollama on this machine", "http://localhost:11434/v1"),
                _Choice("openai", "OpenAI", "https://api.openai.com/v1"),
                _Choice("custom", "Custom endpoint", "any OpenAI-compatible URL"),
            ],
            default="ollama",
        )
        state.model_connector = "openai-compatible"

        if endpoint == "ollama":
            state.openai_base_url = "http://localhost:11434/v1"
            available = _ollama_models() or _fetch_model_ids(state.openai_base_url)
            if not available:
                _note(
                    "No models listed by Ollama. Start it and pull a model first, "
                    "for example: ollama pull qwen2.5-coder:7b"
                )
                continue
            state.openai_coder_model = _select_model(
                "Coder model", available, available[0]
            )
            state.model_key = "not-needed"
        elif endpoint == "openai":
            state.openai_base_url = "https://api.openai.com/v1"
            state.model_key = _prompt_secret(
                "OpenAI API key",
                state.secret("OPENFACTORY_OPENAI_API_KEY"),
                hints=[
                    "Create a key at https://platform.openai.com/api-keys.",
                    "Stored as OPENFACTORY_OPENAI_API_KEY in .openfactory/.env, never in the sandbox.",
                ],
            )
            available = _fetch_model_ids(state.openai_base_url, state.model_key)
            if not available:
                available = ["gpt-4.1", "gpt-4.1-mini", "o4-mini"]
                _note("Could not list models from the OpenAI endpoint; showing presets.")
            state.openai_coder_model = _select_model(
                "Coder model", available, state.openai_coder_model or available[0]
            )
        else:
            _note("Include the full path, for example http://localhost:8080/v1.")
            state.openai_base_url = (
                typer.prompt("Base URL", default=state.openai_base_url).strip()
                or state.openai_base_url
            )
            needs_key = _confirm("Does this endpoint require an API key?", default=False)
            state.model_key = (
                _prompt_secret(
                    "API key",
                    state.secret("OPENFACTORY_OPENAI_API_KEY"),
                    hints=[
                        "Paste the key your endpoint expects. Stored as "
                        "OPENFACTORY_OPENAI_API_KEY in .openfactory/.env."
                    ],
                )
                if needs_key
                else "not-needed"
            )
            available = _fetch_model_ids(
                state.openai_base_url,
                None if state.model_key == "not-needed" else state.model_key,
            )
            if not available:
                _note(
                    f"Could not list models from {state.openai_base_url}. "
                    "Check the URL and key, then try again."
                )
                continue
            state.openai_coder_model = _select_model(
                "Coder model", available, available[0]
            )

        state.model_label = _model_label(state)
        console.print(f"[bold]Agent model:[/bold] {state.model_label}")
        if not verify:
            state.model_verified = False
            return

        check = _verify_model(
            state.openai_base_url,
            state.openai_coder_model,
            None if state.model_key in {"", "not-needed"} else state.model_key,
        )
        action = _handle_check(check, f"Model · {state.openai_coder_model}")
        if action in {"ok", "continue"}:
            state.model_verified = action == "ok"
            state.model_level = check.level if action == "ok" else "fail"
            return


def _prompt_repository(state: _SetupState) -> str | None:
    detected = _github_repo_from_git(state.target) or _github_repo_from_git(Path.cwd())
    current = state.repo or detected
    if current:
        choices = [
            _Choice(current, f"Use {current}", "detected from git" if current == detected else "current"),
            _Choice("__other__", "Enter another repository"),
            _Choice("__none__", "No default repository", "choose per run"),
        ]
        answer = _select("Default repository", choices, default=current)
        if answer == "__none__":
            return None
        if answer == "__other__":
            _note(
                "Use the owner/name from the repository URL, e.g. "
                "github.com/acme/widgets -> acme/widgets."
            )
            return (
                typer.prompt("Repository (owner/name)", default=current).strip() or None
            )
        return answer

    _note(
        "Use the owner/name from the repository URL, e.g. "
        "github.com/acme/widgets -> acme/widgets."
    )
    return (
        typer.prompt(
            "Default GitHub repository (owner/name, blank for per-run)", default=""
        ).strip()
        or None
    )


def _prompt_branch(state: _SetupState) -> str | None:
    detected = _current_branch(state.target) or _current_branch(Path.cwd())
    values = list(dict.fromkeys(value for value in (state.branch, detected, "main", "master") if value))
    choices = [
        _Choice(value, value, "current branch" if value == detected else "")
        for value in values
    ]
    choices.append(_Choice("__other__", "Other branch"))
    answer = _select(
        "Base branch", choices, default=state.branch or detected or "main"
    )
    if answer == "__other__":
        return typer.prompt("Branch name", default="main").strip() or None
    return answer


def _configure_repo(state: _SetupState, *, verify: bool = True) -> None:
    while True:
        preset = _select(
            "Repository setup",
            [
                _Choice("github", "GitHub", "real pull requests; needs a token"),
                _Choice("__none__", "Set up later", "choose a repository per run"),
            ],
            default="github" if state.repo else "github",
        )
        if preset == "__none__":
            state.repo = None
            state.branch = None
            state.pr_review = False
            state.repo_connector = "github"
            state.repo_label = "Configure a repository before running jobs"
            state.repo_verified = False
            return

        state.repo_connector = "github"
        state.repo = _prompt_repository(state)
        if not state.repo:
            state.repo_label = "Configure a repository before running jobs"
            state.repo_verified = False
            return

        state.branch = _prompt_branch(state)
        state.github_token = _prompt_secret(
            "GitHub token (Contents + Pull requests)",
            state.secret("OPENFACTORY_GITHUB_TOKEN"),
            hints=[
                "GitHub -> Settings -> Developer settings -> Personal access tokens "
                "-> Fine-grained tokens -> Generate new token.",
                "Grant access to the repository above with Contents read/write, "
                "Pull requests read/write, and Metadata read.",
                "Classic tokens need the 'repo' scope. Stored as "
                "OPENFACTORY_GITHUB_TOKEN in .openfactory/.env, never in the sandbox.",
            ],
        )
        state.repo_label = f"GitHub · {state.repo}"
        console.print(f"[bold]Repository:[/bold] {state.repo} (branch {state.branch})")

        if not verify:
            state.repo_verified = False
        else:
            check = _verify_github(state.repo, state.github_token or None)
            action = _handle_check(check, f"GitHub · {state.repo}")
            if action not in {"ok", "continue"}:
                continue
            state.repo_verified = action == "ok" and bool(state.github_token)

        state.pr_review = _confirm(
            "Pause for review before merging?", default=state.pr_review
        )
        return


def _configure_checks(state: _SetupState) -> None:
    """Static checks run in the gate container before committing and pushing."""
    state.checks_enabled = _confirm(
        "Run static checks before committing and pushing?", default=state.checks_enabled
    )
    if not state.checks_enabled:
        state.checks_auto = False
        return
    _note(
        [
            "Checks run with `bash -lc` in the sandbox image, workspace mounted,",
            "no network egress — the image must contain the toolchain (ruff,",
            "pytest, node, make…). Failures are reported back to the agent.",
        ]
    )
    state.checks_command = (
        typer.prompt(
            "Static check command (empty = discover per repository)",
            default="",
            show_default=False,
        ).strip()
    )
    if state.checks_command:
        state.checks_auto = _confirm(
            "Also auto-discover per-repository checks?", default=False
        )
    else:
        state.checks_auto = _confirm(
            "Auto-discover checks from each repository?", default=True
        )
    state.checks_attempts = typer.prompt(
        "Fix attempts before asking a human to continue or fail",
        default=state.checks_attempts,
        type=int,
    )


def _agents_label(state: _SetupState) -> str:
    if state.builder_skill.strip() == DEFAULT_BUILDER_SKILL.strip():
        return "factory default"
    return f"customized ({len(state.builder_skill.splitlines())} lines)"


def _configure_agents(state: _SetupState) -> None:
    """Per-agent subsettings; today the builder's skill."""
    _note(
        [
            "The skill is injected into every workspace. It tells the agent it",
            "runs inside a factory, and that static checks are run by the",
            "automation — the agent only fixes reported findings.",
            f"Rendered later to {SKILLS_PATH}/builder/SKILL.md; edit either there",
            "or in openfactory.yaml (agents.builder.skill) and re-run `openfactory up`.",
        ]
    )
    if not _confirm("Customize the builder agent's skill?", default=False):
        return
    edited = typer.edit(text=state.builder_skill, extension=".md")
    if edited is not None and edited.strip():
        state.builder_skill = edited if edited.endswith("\n") else edited + "\n"
    else:
        console.print("[dim]Keeping the current skill.[/dim]")


def _checks_label(state: _SetupState) -> str:
    if not state.checks_enabled:
        return "disabled"
    if state.checks_command:
        label = state.checks_command
    elif state.checks_auto:
        label = "auto-discovered"
    else:
        label = "none configured"
    return f"{label} · {state.checks_attempts} fix attempt(s)"


def _print_summary(state: _SetupState) -> None:
    summary = Table(show_header=False, box=None, padding=(0, 2))
    summary.add_column(style="dim", no_wrap=True)
    summary.add_column(style="bold")
    summary.add_row("Project", state.name)
    summary.add_row("Location", str(state.target))
    summary.add_row(
        "Agent",
        f"Sandboxed OpenCode · {state.model_label}",
    )
    model_check = {
        "ok": "verified",
        "warn": "reachable (rate limited)",
    }.get(state.model_level, "not verified")
    summary.add_row("Model check", model_check)
    summary.add_row(
        "Repository",
        f"{state.repo_label} · {'verified' if state.repo_verified else 'not verified'}",
    )
    summary.add_row(
        "GitHub token",
        _mask(state.github_token) if state.repo else "not configured",
    )
    summary.add_row(
        "Pull requests",
        "Pause for review"
        if state.repo and state.pr_review
        else "Merge automatically"
        if state.repo
        else "Configure a repository first",
    )
    summary.add_row("Checks", _checks_label(state))
    summary.add_row("Builder skill", _agents_label(state))
    summary.add_row(
        "Ports", f"{state.api_port} (API) / {state.cockpit_port} (cockpit)"
    )
    console.print(summary)


# ── core commands ────────────────────────────────────────────────────────────


@app.command()
def version() -> None:
    """Print the OpenFactory version."""
    console.print(f"openfactory {__version__}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Run the backend API (and the in-process worker)."""
    import uvicorn

    uvicorn.run("openfactory.api.app:app", host=host, port=port, reload=reload)


def _configure_network(state: _SetupState) -> None:
    defaults_available = True
    if _interactive() and (
        not _port_available(state.api_port) or not _port_available(state.cockpit_port)
    ):
        _note("A default port is already in use; choose custom ports below.")
        defaults_available = False
    if defaults_available and _confirm(
        f"Use default ports ({state.api_port} / {state.cockpit_port})?", default=True
    ):
        return
    state.api_port = typer.prompt("Backend port", default=state.api_port, type=int)
    state.cockpit_port = typer.prompt(
        "Cockpit port", default=state.cockpit_port, type=int
    )


@app.command()
def init(
    directory: Annotated[Path, typer.Option(help="Project directory")] = Path("."),
    name: Annotated[str | None, typer.Option(help="Project name")] = None,
    model_connector: Annotated[
        str,
        typer.Option(
            help="Model connector (opencode-go, opencode-zen, "
            "openai-compatible, or a plugin)"
        ),
    ] = "opencode-zen",
    coder_model: Annotated[
        str | None,
        typer.Option(
            "--coder-model",
            help="Coder model id from the connector's endpoint — paid or free "
            "(e.g. big-pickle). Pinned as the recommended choice in the "
            "wizard; used directly with --yes.",
        ),
    ] = None,
    repo_connector: Annotated[
        str, typer.Option(help="Repository connector (github or a plugin)")
    ] = "github",
    repo: Annotated[str | None, typer.Option(help="Default GitHub repo, owner/name")] = None,
    branch: Annotated[str | None, typer.Option(help="Default base branch")] = None,
    pr_review: Annotated[
        bool,
        typer.Option("--pr-review/--auto-merge", help="Pause for review before merging a PR"),
    ] = True,
    api_port: Annotated[int, typer.Option(help="Backend port")] = 8000,
    cockpit_port: Annotated[int, typer.Option(help="Cockpit port")] = 5173,
    sandbox_image: Annotated[str, typer.Option(help="Sandbox image tag")] = "openfactory-sandbox:dev",
    static_check_command: Annotated[
        str | None,
        typer.Option(
            "--static-check-command",
            help="Static check command for the gate before commit and push. "
            "Pass an empty string to enable only auto-discovery; omit for no checks.",
        ),
    ] = None,
    verify: Annotated[
        bool,
        typer.Option(
            "--verify/--no-verify",
            help="Verify model and GitHub connectivity during setup",
        ),
    ] = True,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Non-interactive, accept defaults")] = False,
    force: Annotated[bool, typer.Option(help="Overwrite an existing manifest and .env")] = False,
) -> None:
    """Guided setup: write the manifest, secrets, and gateway config.

    Everything is written under `.openfactory/`, so setup can be reset by
    deleting one directory. Setup only configures the production factory: a real
    OpenCode model and, optionally, a real GitHub repository. Test fixtures and
    demo agents are never offered.
    """
    target = directory.resolve()
    target.mkdir(parents=True, exist_ok=True)
    manifest_path = target / MANIFEST_PATH
    env_path = target / ENV_PATH
    if not force and (manifest_path.exists() or env_path.exists()):
        console.print(
            f"[red]{MANIFEST_PATH} or {ENV_PATH} already exists.[/red] "
            "Use --force to overwrite, or edit them directly."
        )
        raise typer.Exit(1)

    # Create the state directory as the invoking user before anything else
    # touches it, and refuse early when it is not writable — otherwise the
    # wizard would only fail at the very end, after every question.
    _ensure_state_dir(target)

    if model_connector not in available_model_connectors():
        choices = ", ".join(sorted(available_model_connectors()))
        console.print(f"[red]unknown model connector {model_connector!r}[/red] (choose from {choices})")
        raise typer.Exit(1)
    if repo_connector not in available_repo_providers():
        choices = ", ".join(sorted(available_repo_providers()))
        console.print(f"[red]unknown repo connector {repo_connector!r}[/red] (choose from {choices})")
        raise typer.Exit(1)

    existing = _read_env_file(env_path)
    if not existing:
        legacy_env = target / ".env"
        if legacy_env.is_file():
            existing = _read_env_file(legacy_env)
            console.print(
                "[dim]Using existing secrets from the legacy root .env; "
                "they will be written to .openfactory/.env.[/dim]"
            )
    defaults = _MODEL_PRESETS.get(model_connector, _MODEL_PRESETS["opencode-zen"])
    state = _SetupState(
        target=target,
        name=name or target.name or "openfactory",
        existing=existing,
        model_connector=model_connector,
        zen_base_url=defaults["base"],
        zen_coder_model=defaults["coder"],
        openai_base_url="https://api.openai.com/v1",
        openai_coder_model="gpt-4.1",
        model_key=os.getenv("OPENCODE_API_KEY") or existing.get("OPENCODE_API_KEY", ""),
        repo_connector=repo_connector,
        repo=repo,
        branch=branch,
        pr_review=pr_review,
        api_port=api_port,
        cockpit_port=cockpit_port,
        sandbox_image=sandbox_image,
        github_token=os.getenv("OPENFACTORY_GITHUB_TOKEN")
        or existing.get("OPENFACTORY_GITHUB_TOKEN", ""),
    )
    if static_check_command is not None:
        # Non-interactive configuration of the checks gate.
        state.checks_enabled = True
        state.checks_command = static_check_command.strip()
        state.checks_auto = not state.checks_command
    if model_connector == "openai-compatible":
        state.model_key = os.getenv("OPENFACTORY_OPENAI_API_KEY") or existing.get(
            "OPENFACTORY_OPENAI_API_KEY", ""
        )
    if coder_model and coder_model.strip():
        # Any model the endpoint offers — free ones such as big-pickle
        # included — can be selected without paging through the wizard.
        if model_connector == "openai-compatible":
            state.openai_coder_model = coder_model.strip()
        else:
            state.zen_coder_model = coder_model.strip()

    if not yes:
        _section("Project", f"Creating a factory in {target}. Enter accepts each default.")
        if not name:
            state.name = (
                typer.prompt("Project name", default=state.name).strip() or state.name
            )

        _section(
            "Model",
            "Choose how OpenFactory writes code. Hosted options need an "
            "OpenCode API key; a local endpoint may not.",
        )
        _configure_model(state, verify=verify)

        _section(
            "Repository",
            "Choose where OpenFactory works and whether it opens real pull requests.",
        )
        _configure_repo(state, verify=verify)

        _section(
            "Checks",
            "Static checks gate commits and pushes; failures go back to the agent.",
        )
        _configure_checks(state)

        _section(
            "Agents",
            "One subsetting per agent. The builder's skill steers its behavior.",
        )
        _configure_agents(state)

        _section("Network", "Local ports for the API and cockpit.")
        _configure_network(state)

        while True:
            _section("Summary", "Confirm the setup before files are written.")
            _print_summary(state)
            action = _select(
                "What next?",
                [
                    _Choice("write", "Write configuration", "save and continue"),
                    _Choice("model", "Change model", state.model_label),
                    _Choice("repository", "Change repository", state.repo_label),
                    _Choice("checks", "Change checks", _checks_label(state)),
                    _Choice("agents", "Change agent skill", _agents_label(state)),
                    _Choice("network", "Change ports", f"{state.api_port}/{state.cockpit_port}"),
                    _Choice("cancel", "Cancel", "nothing is written"),
                ],
                default="write",
            )
            if action == "write":
                break
            if action == "cancel":
                console.print("[yellow]Cancelled; nothing was written.[/yellow]")
                raise typer.Exit(1)
            if action == "model":
                _section("Model", "Update the model connection.")
                _configure_model(state, verify=verify)
            elif action == "repository":
                _section("Repository", "Update the repository connection.")
                _configure_repo(state, verify=verify)
            elif action == "checks":
                _section("Checks", "Update the static checks gate.")
                _configure_checks(state)
            elif action == "agents":
                _section("Agents", "Update the builder skill.")
                _configure_agents(state)
            elif action == "network":
                _section("Network", "Update local ports.")
                state.api_port = typer.prompt(
                    "Backend port", default=state.api_port, type=int
                )
                state.cockpit_port = typer.prompt(
                    "Cockpit port", default=state.cockpit_port, type=int
                )
    else:
        if state.model_connector == "openai-compatible":
            if not state.model_key:
                # Local endpoints are usually keyless; verification reports
                # hosted endpoints that actually need a key.
                state.model_key = "not-needed"
        elif connector_requires_key(state.model_connector) and not state.model_key:
            console.print(
                "[red]An OpenCode API key is required. Create one at "
                "https://opencode.ai/console (Account -> Personal API keys), "
                "then set OPENCODE_API_KEY and run again, or use the "
                "interactive setup.[/red]"
            )
            raise typer.Exit(1)
        state.model_label = _model_label(state)
        state.repo_label = (
            f"GitHub · {state.repo}" if state.repo else "Configure a repository before running jobs"
        )
        if state.repo and not state.github_token:
            console.print(
                "[red]A GitHub token is required. Create a fine-grained token "
                "with Contents and Pull requests read/write, then set "
                "OPENFACTORY_GITHUB_TOKEN and run again, or use the "
                "interactive setup.[/red]"
            )
            raise typer.Exit(1)
        if verify:
            model_check = _verify_model(
                state.model_base,
                state.coder_model,
                state.model_key_for_check,
                session_id=(
                    _OPENCODE_SESSION_ID
                    if state.model_connector.startswith("opencode")
                    else None
                ),
            )
            _handle_check(model_check, f"Model · {state.coder_model}")
            state.model_verified = model_check.ok
            state.model_level = model_check.level
            if state.repo:
                repo_check = _verify_github(state.repo, state.github_token or None)
                _handle_check(repo_check, f"GitHub · {state.repo}")
                state.repo_verified = repo_check.ok and bool(state.github_token)
        _print_summary(state)

    opencode_key: str
    openai_key: str
    if state.model_connector == "openai-compatible":
        opencode_key = state.secret("OPENCODE_API_KEY")
        openai_key = state.model_key
    else:
        opencode_key = state.model_key
        openai_key = state.secret("OPENFACTORY_OPENAI_API_KEY")

    manifest = Manifest(
        project=ProjectConfig(name=state.name),
        runtime=RuntimeConfig(
            env="dev", api_port=state.api_port, cockpit_port=state.cockpit_port
        ),
        models=ModelsConfig(
            connector=state.model_connector,
            zen_base_url=state.zen_base_url,
            zen_coder_model=state.zen_coder_model,
            openai_base_url=state.openai_base_url,
            openai_coder_model=state.openai_coder_model,
        ),
        repository=RepositoryConfig(
            connector=state.repo_connector,
            default=state.repo,
            default_branch=state.branch,
            pr_review=state.pr_review if state.repo else False,
        ),
        sandbox=SandboxConfig(image=state.sandbox_image),
        checks=ChecksConfig(
            auto=state.checks_auto if state.checks_enabled else False,
            attempts=state.checks_attempts,
            checks=[
                CheckSpec(name="static", command=state.checks_command)
            ]
            if state.checks_enabled and state.checks_command
            else [],
        ),
        agents={"builder": AgentConfig(skill=state.builder_skill)},
        plugins=PluginsConfig(path=str(PLUGINS_PATH)),
    )
    secrets = {
        "LITELLM_MASTER_KEY": os.getenv("LITELLM_MASTER_KEY")
        or existing.get("LITELLM_MASTER_KEY", "sk-openfactory-master"),
        "LITELLM_DB_PASSWORD": os.getenv("LITELLM_DB_PASSWORD")
        or existing.get("LITELLM_DB_PASSWORD", "openfactory-local"),
        "OPENCODE_API_KEY": opencode_key,
        "OPENFACTORY_OPENAI_API_KEY": openai_key,
        "OPENFACTORY_GITHUB_TOKEN": state.github_token,
    }
    save_manifest(manifest, manifest_path)
    write_env(env_path, manifest, secrets=secrets)
    gateway = _render_gateway(manifest, target)
    skills = _render_agent_skills(manifest, target)
    plugin_dir = target / manifest.plugins.path
    plugin_dir.mkdir(parents=True, exist_ok=True)
    readme = plugin_dir / "README.md"
    if not readme.exists():
        readme.write_text(PLUGIN_README, encoding="utf-8")

    stack = _ensure_stack_files(target)

    console.print(
        Panel.fit(
            f"[green]Wrote[/green] [cyan]{manifest_path.relative_to(target)}[/cyan], "
            f"[cyan]{env_path.relative_to(target)}[/cyan], "
            f"[cyan]{gateway.relative_to(target)}[/cyan]\n"
            f"Agent model: [bold]{state.model_label}[/bold]\n"
            f"Repository: [bold]{state.repo_label}[/bold]\n"
            f"Agent skills: [cyan]{skills[0].relative_to(target)}[/cyan] "
            f"({_agents_label(state)})\n"
            f"Connector plugins: [cyan]{plugin_dir.relative_to(target)}[/cyan]\n"
            f"Compose stack: [cyan]{'ready' if (target / COMPOSE_PATH).is_file() else 'not found'}[/cyan]\n\n"
            "Next:\n"
            "  [bold]openfactory up[/bold]        start the stack\n"
            "  [bold]openfactory status[/bold]    check health and the active model\n"
            "  [bold]openfactory doctor[/bold]    diagnose prerequisites\n"
            f"  [bold]openfactory reset[/bold]     delete [cyan]{STATE_DIR_NAME}/[/cyan]",
            title="OpenFactory is configured",
        )
    )
    if stack is None:
        console.print(
            "[yellow]No Compose stack was found next to this project.[/yellow] "
            "Run OpenFactory from its checkout, or copy compose.yaml and the "
            "build contexts here before `openfactory up`."
        )


@app.command()
def up(
    foreground: Annotated[bool, typer.Option("--foreground", "-f", help="Run attached")] = False,
    build: Annotated[bool, typer.Option("--build/--no-build")] = True,
) -> None:
    """Render the gateway config and start the Compose stack."""
    target = Path.cwd()
    try:
        manifest = load_manifest(target / MANIFEST)
    except (FileNotFoundError, ValueError) as exc:
        if (target / "openfactory.yaml").is_file():
            console.print(
                "[yellow]Found a legacy root openfactory.yaml.[/yellow] "
                "Move it into .openfactory/ or re-run [bold]openfactory init[/bold]."
            )
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    # Pre-create the bind-mount host paths as the invoking user so Docker
    # never auto-creates them root-owned.
    _ensure_state_dir(target)
    stack = _ensure_stack_files(target)
    if not (target / COMPOSE_PATH).is_file():
        console.print(
            f"[red]{COMPOSE_PATH} is missing.[/red] Run `openfactory init` from the "
            "OpenFactory checkout, or copy the Compose stack into this project."
        )
        raise typer.Exit(1)
    gateway = _render_gateway(manifest, target)
    console.print(f"[dim]rendered[/dim] {gateway.relative_to(target)}")
    for skill in _render_agent_skills(manifest, target):
        console.print(f"[dim]rendered[/dim] {skill.relative_to(target)}")
    _ensure_sandbox_image(manifest, stack)
    compose_env = _compose_env(manifest, stack)
    _preflight_registry(target, compose_env)
    args = ["up"]
    if build:
        args.append("--build")
    if not foreground:
        args.append("-d")
    code = _compose(args, cwd=target, env=compose_env)
    if code == 0 and not foreground:
        console.print(
            f"[green]OpenFactory is up[/green] — cockpit "
            f"[bold]http://127.0.0.1:{manifest.runtime.cockpit_port}[/bold], "
            f"API [bold]http://127.0.0.1:{manifest.runtime.api_port}[/bold]"
        )


def _try_manifest(target: Path) -> Manifest | None:
    try:
        return load_manifest(target / MANIFEST)
    except (FileNotFoundError, ValueError):
        return None


@app.command()
def down(volumes: Annotated[bool, typer.Option("--volumes", "-v", help="Remove volumes")] = False) -> None:
    """Stop the Compose stack."""
    target = Path.cwd()
    args = ["down"]
    if volumes:
        args.append("--volumes")
    manifest = _try_manifest(target)
    stack = _stack_root()
    _compose(args, cwd=target, env=_compose_env(manifest, stack) if manifest else None)


@app.command()
def logs(
    service: Annotated[str | None, typer.Argument(help="Service name")] = None,
    tail: Annotated[int, typer.Option(help="Lines to show")] = 200,
) -> None:
    """Show (and follow) stack logs."""
    target = Path.cwd()
    args = ["logs", "-f", "--tail", str(tail)]
    if service:
        args.append(service)
    manifest = _try_manifest(target)
    stack = _stack_root()
    _compose(args, cwd=target, env=_compose_env(manifest, stack) if manifest else None)


@app.command()
def status() -> None:
    """Show Compose services, backend health, and pending decisions."""
    target = Path.cwd()
    manifest = _try_manifest(target)
    stack = _stack_root()
    _require_binary("docker")
    try:
        completed = subprocess.run(
            [*_compose_base(target), "ps", "--format", "json"],
            cwd=target,
            capture_output=True,
            text=True,
            check=False,
            env=_compose_env(manifest, stack) if manifest else None,
        )
    except OSError as exc:
        console.print(f"[red]docker compose failed: {exc}[/red]")
        raise typer.Exit(1) from exc

    table = Table(title="OpenFactory stack")
    table.add_column("service", style="cyan", no_wrap=True)
    table.add_column("state")
    table.add_column("ports", style="dim")
    rows = []
    for line in completed.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    for row in rows:
        table.add_row(
            str(row.get("Service") or row.get("Name") or "?"),
            str(row.get("State") or row.get("Status") or "?"),
            str(row.get("Ports") or ""),
        )
    console.print(table)

    base = f"http://127.0.0.1:{manifest.runtime.api_port if manifest else 8000}"
    health = _health(base)
    configured_model = manifest.settings().coder_model_id if manifest else "?"
    configured_connector = manifest.models.connector if manifest else "?"
    if health:
        model = health.get("model") or configured_model
        connector = health.get("model_connector") or configured_connector
        agent = health.get("agent") or "opencode"
        console.print(
            f"[green]backend healthy[/green] (v{health.get('version')}, "
            f"agent={agent}, model=[bold]{model}[/bold] via {connector})"
        )
        try:
            pending = httpx.get(f"{base}/api/interrupts", params={"status": "pending"}, timeout=2.0)
            if pending.status_code == 200:
                count = len(pending.json())
                style = "yellow" if count else "green"
                console.print(f"[{style}]{count} pending decision(s)[/{style}]")
        except httpx.HTTPError:
            pass
    else:
        console.print(
            f"[yellow]backend not reachable at {base}[/yellow] "
            f"[dim](configured model: {configured_model} via {configured_connector})[/dim]"
        )


_ACTIVE_RUN_STATUSES = {"queued", "running", "needs_input"}


@app.command()
def cancel(
    run_id: Annotated[
        str | None,
        typer.Argument(help="Run id; omit it to cancel every active run"),
    ] = None,
) -> None:
    """Cancel a run — including one stuck in an endless loop.

    A queued or paused run is cancelled immediately. A running run is
    interrupted where it stands and its sandbox container is stopped. Without
    a run id, every active run is cancelled. The backend must be up.
    """
    target = Path.cwd()
    manifest = _try_manifest(target)
    base = f"http://127.0.0.1:{manifest.runtime.api_port if manifest else 8000}"
    try:
        with httpx.Client(timeout=10.0) as client:
            targets: list[str]
            if run_id is None:
                listing = client.get(f"{base}/api/runs")
                listing.raise_for_status()
                targets = [
                    str(item["id"])
                    for item in listing.json()
                    if item.get("status") in _ACTIVE_RUN_STATUSES
                ]
                if not targets:
                    console.print("[green]No active runs to cancel.[/green]")
                    return
            else:
                targets = [run_id]

            failed = False
            for identifier in targets:
                response = client.post(f"{base}/api/runs/{identifier}/cancel")
                if response.status_code == 404:
                    console.print(f"[red]run {identifier} was not found[/red]")
                    failed = True
                    continue
                if response.status_code >= 400:
                    console.print(
                        f"[red]could not cancel {identifier} "
                        f"({response.status_code}: {_response_detail(response)})[/red]"
                    )
                    failed = True
                    continue
                cancelled: dict = response.json()
                if cancelled.get("cancel_requested"):
                    console.print(
                        f"[yellow]{identifier}[/yellow] — stopping; it will be "
                        "marked cancelled within a few seconds"
                    )
                else:
                    console.print(f"[green]{identifier} — cancelled[/green]")
            if failed:
                raise typer.Exit(1)
    except httpx.HTTPError as exc:
        console.print(
            f"[red]could not reach the backend at {base}[/red] "
            f"[dim]({exc}; is the factory up? run `openfactory up`)[/dim]"
        )
        raise typer.Exit(1) from exc


@app.command()
def doctor() -> None:
    """Check Docker, git, configuration, credentials, and running services."""
    checks: list[tuple[str, str, str]] = []

    def add(level: str, name: str, detail: str) -> None:
        checks.append((level, name, detail))

    target = Path.cwd()
    for binary in ("docker", "git"):
        add("ok" if shutil.which(binary) else "fail", binary, shutil.which(binary) or "not on PATH")

    writable = _state_dir_writable(target / STATE_DIR)
    add(
        "ok" if writable else "fail",
        "state dir",
        f"{STATE_DIR_NAME}/ writable"
        if writable
        else f"{STATE_DIR_NAME}/ not writable by the current user (root-owned? "
        "fix with sudo chown -R $(id -u):$(id -g) .openfactory)",
    )

    if shutil.which("docker"):
        try:
            compose = subprocess.run(
                ["docker", "compose", "version", "--short"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            compose = None
        if compose and compose.returncode == 0:
            add("ok", "docker compose", compose.stdout.strip())
        else:
            add("fail", "docker compose", "not available")

    manifest: Manifest | None = None
    try:
        manifest = load_manifest(target / MANIFEST)
        add("ok", str(MANIFEST_PATH), "present")
    except (FileNotFoundError, ValueError) as exc:
        add("fail", str(MANIFEST_PATH), str(exc))

    if (target / ENV_PATH).is_file():
        add("ok", str(ENV_PATH), "present")
    else:
        add("fail", str(ENV_PATH), "missing (run `openfactory init`)")

    if (target / COMPOSE_PATH).is_file():
        add("ok", "compose stack", str(COMPOSE_PATH))
    else:
        add("fail", "compose stack", "missing (run `openfactory init`)")

    if manifest:
        settings = get_settings()
        from_manifest = manifest.settings()
        connector = manifest.models.connector
        model = from_manifest.coder_model_id
        base_url = (
            from_manifest.zen_base_url
            if connector.startswith("opencode")
            else from_manifest.openai_base_url
        )
        add("ok", "agent", f"OpenCode · {model} via {connector}")
        if connector_requires_key(connector):
            key = (
                settings.opencode_api_key
                if connector.startswith("opencode")
                else settings.openai_api_key
            )
            add("ok" if key else "fail", "model key", "configured" if key else "missing")
        else:
            key = None
            add("ok", "model key", "not required")
        check = _verify_model(
            base_url,
            model,
            key,
            session_id=_OPENCODE_SESSION_ID if connector.startswith("opencode") else None,
        )
        level = {"ok": "ok", "warn": "warn", "fail": "fail"}[check.level]
        add(level, "model connection", check.detail)

        gateway_level, gateway_detail = _verify_gateway(
            settings.litellm_base_url,
            settings.litellm_master_key,
            from_manifest.coder_model.split("/")[-1],
        )
        add(gateway_level, "gateway connection", gateway_detail)

        if manifest.repository.default:
            token = settings.github_token
            add(
                "ok" if token else "fail",
                "github token",
                "configured" if token else "missing",
            )
            repo_check = _verify_github(manifest.repository.default, token)
            add(
                {"ok": "ok", "warn": "warn", "fail": "fail"}[repo_check.level],
                "github connection",
                repo_check.detail,
            )
        elif manifest.repository.connector == "github":
            add("warn", "repository", "no default repository configured")

        base = f"http://127.0.0.1:{manifest.runtime.api_port}"
        add("ok" if _health(base) else "warn", "backend", base)

    table = Table(title="openfactory doctor")
    table.add_column("check", style="cyan", no_wrap=True)
    table.add_column("status")
    table.add_column("detail", style="dim")
    icons = {"ok": "[green]ok[/green]", "warn": "[yellow]warn[/yellow]", "fail": "[red]fail[/red]"}
    for level, name, detail in checks:
        table.add_row(name, icons.get(level, level), detail)
    console.print(table)
    if any(level == "fail" for level, _, _ in checks):
        raise typer.Exit(1)


@app.command()
def reset(
    force: Annotated[
        bool, typer.Option("--force", "-f", help="Delete without confirmation")
    ] = False,
    keep_data: Annotated[
        bool,
        typer.Option("--keep-data", help="Keep runtime data and workspaces"),
    ] = False,
) -> None:
    """Delete generated configuration and runtime state."""
    target = Path.cwd()
    state_dir = target / STATE_DIR
    if not state_dir.exists():
        console.print(
            f"[dim]Nothing to reset: {STATE_DIR_NAME}/ does not exist.[/dim]"
        )
        return
    if (target / COMPOSE_PATH).is_file():
        console.print(
            "[dim]If the stack is running, stop it first with "
            "`openfactory down`.[/dim]"
        )
    if not force:
        what = "configuration and runtime data" if not keep_data else "configuration"
        if not typer.confirm(f"Delete {what} under {STATE_DIR_NAME}/?", default=False):
            console.print("[yellow]Cancelled.[/yellow]")
            raise typer.Exit(1)
    try:
        if keep_data:
            data_dir = (target / DATA_PATH).resolve()
            for child in state_dir.iterdir():
                if child.resolve() == data_dir:
                    continue
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            console.print(
                f"[green]Removed[/green] generated config from {STATE_DIR_NAME}/ "
                f"[dim](kept {DATA_PATH})[/dim]"
            )
        else:
            shutil.rmtree(state_dir)
            console.print(f"[green]Removed[/green] {STATE_DIR_NAME}/")
    except PermissionError:
        console.print(
            f"[red]Some files under {STATE_DIR_NAME}/ could not be deleted by "
            "the current user.[/red] They are probably owned by root, which "
            "happens when Docker creates missing bind-mount paths. Remove them "
            "with:"
        )
        console.print(f"  [bold]sudo rm -rf {STATE_DIR_NAME}[/bold]")
        raise typer.Exit(1) from None
    console.print("Run [bold]openfactory init[/bold] to set up again.")


@app.command()
def migrate() -> None:
    """Apply additive schema migrations to the local database."""
    from .store import Store

    settings = get_settings()
    settings.ensure_dirs()
    asyncio.run(Store(settings.db_path).init())
    console.print(f"[green]migrated[/green] {settings.db_path}")


# ── scaffolds ────────────────────────────────────────────────────────────────


@add_app.command("connector")
def add_connector(
    kind: Annotated[str, typer.Argument(help="model or repo")],
    name: Annotated[str, typer.Argument(help="Connector name")],
    directory: Annotated[Path | None, typer.Option(help="Plugin directory")] = None,
    description: Annotated[str | None, typer.Option(help="Human description")] = None,
    force: Annotated[bool, typer.Option(help="Overwrite an existing file")] = False,
) -> None:
    """Scaffold a model or repository connector plugin."""
    kind = kind.lower().strip()
    if kind not in {"model", "repo"}:
        console.print("[red]kind must be 'model' or 'repo'[/red]")
        raise typer.Exit(1)
    target = Path.cwd()
    if directory is None:
        try:
            manifest = load_manifest(target / MANIFEST)
            directory = target / manifest.plugins.path
        except (FileNotFoundError, ValueError):
            directory = target / PLUGINS_PATH
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    readme = directory / "README.md"
    if not readme.exists():
        readme.write_text(PLUGIN_README, encoding="utf-8")

    module = python_name(name)
    file = directory / f"{module}.py"
    if file.exists() and not force:
        console.print(f"[red]{file} already exists[/red] (use --force to overwrite)")
        raise typer.Exit(1)
    label = description or f"{name} connector"
    content = (
        model_connector_template(name, label)
        if kind == "model"
        else repo_connector_template(name, label)
    )
    file.write_text(content, encoding="utf-8")
    console.print(f"[green]created[/green] {file}")
    console.print(
        f"Add [cyan]{directory}[/cyan] to the backend plugin path "
        f"(OPENFACTORY_PLUGIN_PATH) if it is outside the default directory."
    )
    if kind == "model":
        console.print(
            f"Then select it with [bold]OPENFACTORY_MODEL_CONNECTOR={name}[/bold] "
            "and run `openfactory up`."
        )
    else:
        console.print(
            f"Then select it with [bold]OPENFACTORY_REPO_CONNECTOR={name}[/bold] "
            "in .openfactory/openfactory.yaml/.env."
        )


# ── model inspection ─────────────────────────────────────────────────────────


@models_app.command("connectors")
def list_connectors() -> None:
    """List available model connectors (including plugins)."""
    settings = get_settings()
    load_plugins(settings)
    table = Table(title="Model connectors")
    table.add_column("name", style="cyan", no_wrap=True)
    table.add_column("description")
    for name, connector in sorted(available_model_connectors().items()):
        table.add_row(name, connector.description)
    console.print(table)

    repos = available_repo_providers()
    repo_table = Table(title="Repo connectors")
    repo_table.add_column("name", style="cyan", no_wrap=True)
    for name in sorted(repos):
        repo_table.add_row(name)
    console.print(repo_table)


@models_app.command("render")
def render(
    connector: Annotated[str | None, typer.Option(help="Model connector name")] = None,
    output: Annotated[Path, typer.Option(help="Where to write the LiteLLM config")] = Path(
        GATEWAY_PATH
    ),
) -> None:
    """Render the LiteLLM gateway config for a model connector."""
    settings = get_settings()
    load_plugins(settings)
    if connector:
        update: dict[str, str] = {"model_connector": connector}
        preset = _MODEL_PRESETS.get(connector)
        if preset and "base" in preset and connector != "openai-compatible":
            # The endpoint belongs to the connector: switching to opencode-go
            # must not keep the Console base (Go needs its own URL, and it
            # requires the session header this connector adds).
            update["zen_base_url"] = preset["base"]
        settings = settings.model_copy(update=update)
    try:
        content = render_litellm_config(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    console.print(
        f"[green]wrote[/green] {output} [dim](connector: {settings.model_connector})[/dim]"
    )
