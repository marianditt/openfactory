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
from .connectors.models import available_model_connectors, render_litellm_config
from .connectors.plugins import load_plugins
from .connectors.repos import available_repo_providers
from .manifest import (
    MANIFEST_NAME,
    AgentConfig,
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
MANIFEST = Path(MANIFEST_NAME)


# ── helpers ──────────────────────────────────────────────────────────────────


def _require_binary(name: str) -> str:
    found = shutil.which(name)
    if not found:
        console.print(f"[red]{name} was not found on PATH.[/red]")
        raise typer.Exit(1)
    return found


def _compose(
    args: list[str],
    *,
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
) -> int:
    _require_binary("docker")
    command = ["docker", "compose", *args]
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


def _ensure_stack_files(target: Path) -> Path | None:
    """Copy the Compose stack and fixture repo into a fresh project directory."""
    root = _stack_root()
    if root is None:
        return None
    if not (target / "compose.yaml").exists():
        shutil.copy2(root / "compose.yaml", target / "compose.yaml")
    fixtures = target / "fixtures" / "demo-repo"
    source_fixtures = root / "fixtures" / "demo-repo"
    if not fixtures.exists() and source_fixtures.is_dir():
        shutil.copytree(source_fixtures, fixtures)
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
            ["docker", "compose", "config", "--format", "json"],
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
    if manifest.agent.fake or stack is None:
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
    load_plugins(settings)
    content = render_litellm_config(settings)
    output = target / "docker" / "litellm" / "config.yaml"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    return output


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


def _prompt_secret(
    label: str,
    default: str = "",
    hints: str | list[str] | None = None,
    optional: bool = False,
) -> str:
    if default:
        console.print(f"[dim]{label} is already set; keeping the existing value.[/dim]")
        return default
    if hints:
        _note(hints)
    suffix = " (optional, Enter to skip)" if optional else ""
    value = typer.prompt(f"{label}{suffix}", hide_input=True, default="", show_default=False)
    return value.strip()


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


@app.command()
def init(
    directory: Annotated[Path, typer.Option(help="Project directory")] = Path("."),
    name: Annotated[str | None, typer.Option(help="Project name")] = None,
    model_connector: Annotated[
        str,
        typer.Option(help="Model connector (opencode-zen, opencode-go, or openai-compatible)"),
    ] = "opencode-zen",
    repo_connector: Annotated[
        str, typer.Option(help="Repository connector (auto, fixture, github, ...)")
    ] = "auto",
    repo: Annotated[str | None, typer.Option(help="Default GitHub repo, owner/name")] = None,
    branch: Annotated[str | None, typer.Option(help="Default base branch")] = None,
    pr_review: Annotated[
        bool,
        typer.Option("--pr-review/--auto-merge", help="Pause for review before merging a PR"),
    ] = True,
    fake: Annotated[bool, typer.Option("--fake/--real", help="Use the deterministic agent")] = True,
    api_port: Annotated[int, typer.Option(help="Backend port")] = 8000,
    cockpit_port: Annotated[int, typer.Option(help="Cockpit port")] = 5173,
    sandbox_image: Annotated[str, typer.Option(help="Sandbox image tag")] = "openfactory-sandbox:dev",
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Non-interactive, accept defaults")] = False,
    force: Annotated[bool, typer.Option(help="Overwrite an existing manifest and .env")] = False,
) -> None:
    """Guided setup: write openfactory.yaml, .env, and the gateway config."""
    target = directory.resolve()
    target.mkdir(parents=True, exist_ok=True)
    manifest_path = target / MANIFEST_NAME
    env_path = target / ".env"
    if not force and (manifest_path.exists() or env_path.exists()):
        console.print(
            "[red]openfactory.yaml or .env already exists.[/red] "
            "Use --force to overwrite, or edit them directly."
        )
        raise typer.Exit(1)

    existing = _read_env_file(env_path)

    def secret_default(name: str) -> str:
        return os.getenv(name) or existing.get(name, "")

    zen_base_url = "https://opencode.ai/zen/v1"
    zen_coder_model = "gpt-5.3-codex"
    zen_planner_model = "claude-haiku-4-5"
    openai_base_url = "https://api.openai.com/v1"
    openai_coder_model = "gpt-4.1"
    openai_planner_model = "gpt-4.1-mini"
    if model_connector == "opencode-go":
        zen_base_url = "https://opencode.ai/inference/go/v1"
        zen_coder_model = "kimi-k3"
        zen_planner_model = "glm-5.3-flash"
    model_label = "Built-in demo agent (no key)"
    repo_label = "Demo repository"

    if not yes:
        _section("Project", f"Creating a factory in {target}. Enter accepts each default.")
        if not name:
            name = typer.prompt("Project name", default=target.name or "openfactory")

        _section(
            "Model",
            "Choose how OpenFactory writes code. Starting without a key is supported.",
        )
        preset = (
            "demo"
            if fake
            else "opencode-go"
            if model_connector == "opencode-go"
            else "opencode-console"
            if model_connector == "opencode-zen"
            else "openai-compatible"
        )
        preset = _select(
            "Model setup",
            [
                _Choice("demo", "Built-in demo agent", "no key - deterministic edits"),
                _Choice("opencode-go", "OpenCode Go", "API key - subscription models"),
                _Choice("opencode-console", "OpenCode Console", "API key - pay-as-you-go"),
                _Choice(
                    "openai-compatible",
                    "Local or OpenAI-compatible",
                    "Ollama, vLLM, any compatible URL",
                ),
            ],
            default=preset,
        )

        if preset == "demo":
            fake = True
            model_label = "Built-in demo agent (no key)"
        elif preset == "opencode-go":
            fake = False
            model_connector = "opencode-go"
            zen_base_url = "https://opencode.ai/inference/go/v1"
            zen_coder_model = "kimi-k3"
            zen_planner_model = "glm-5.3-flash"
            _note(
                "OpenCode's free models only run inside OpenCode. "
                "OpenFactory uses a Go key for hosted models."
            )
            key = _prompt_secret(
                "OpenCode Go API key",
                secret_default("OPENCODE_API_KEY"),
                hints=[
                    "Sign in at https://opencode.ai/console and open the account menu (top right).",
                    "Account -> Personal API keys -> Add API key.",
                    "A Go subscription covers this key; stored as OPENCODE_API_KEY in .env.",
                ],
                optional=True,
            )
            if key:
                os.environ["OPENCODE_API_KEY"] = key
                model_label = f"OpenCode Go ({zen_coder_model})"
            else:
                fake = True
                model_label = "Built-in demo agent (no key)"
                console.print(
                    "[yellow]No key entered - using the demo agent. "
                    f"Add OPENCODE_API_KEY to {env_path.name} and re-run setup for real models.[/yellow]"
                )
        elif preset == "opencode-console":
            fake = False
            model_connector = "opencode-zen"
            _note(
                "OpenCode's free models only run inside OpenCode. "
                "OpenFactory uses a Console key for hosted models."
            )
            key = _prompt_secret(
                "OpenCode Console API key",
                secret_default("OPENCODE_API_KEY"),
                hints=[
                    "Sign in at https://opencode.ai/console and add credits under Billing.",
                    "Account menu (top right) -> Account -> Personal API keys -> Add API key.",
                    "Stored as OPENCODE_API_KEY in .env, not in the sandbox.",
                ],
                optional=True,
            )
            if key:
                os.environ["OPENCODE_API_KEY"] = key
                model_label = f"OpenCode Console ({zen_coder_model})"
            else:
                fake = True
                model_label = "Built-in demo agent (no key)"
                console.print(
                    "[yellow]No key entered - using the demo agent. "
                    f"Add OPENCODE_API_KEY to {env_path.name} and re-run setup for real models.[/yellow]"
                )
        else:
            fake = False
            model_connector = "openai-compatible"
            endpoint = _select(
                "Endpoint",
                [
                    _Choice("ollama", "Ollama on this machine", "http://localhost:11434/v1"),
                    _Choice("openai", "OpenAI", "https://api.openai.com/v1"),
                    _Choice("custom", "Custom endpoint", "any OpenAI-compatible URL"),
                ],
                default="ollama",
            )
            if endpoint == "ollama":
                openai_base_url = "http://localhost:11434/v1"
                available = _ollama_models()
                if available:
                    openai_coder_model = _select(
                        "Coder model",
                        [_Choice(model, model) for model in available],
                        default=openai_coder_model if openai_coder_model in available else available[0],
                    )
                    planner_options = [
                        _Choice("__same__", "Same as the coder model", openai_coder_model)
                    ] + [_Choice(model, model) for model in available]
                    planner = _select(
                        "Planner model",
                        planner_options,
                        default="__same__",
                    )
                    openai_planner_model = (
                        openai_coder_model if planner == "__same__" else planner
                    )
                else:
                    _note("No Ollama models found; enter one you have pulled.")
                    openai_coder_model = (
                        typer.prompt("Coder model", default=openai_coder_model).strip()
                        or openai_coder_model
                    )
                    openai_planner_model = (
                        typer.prompt("Planner model", default=openai_coder_model).strip()
                        or openai_coder_model
                    )
                os.environ["OPENFACTORY_OPENAI_API_KEY"] = "not-needed"
                model_label = f"Ollama ({openai_coder_model})"
            else:
                if endpoint == "openai":
                    openai_base_url = "https://api.openai.com/v1"
                else:
                    _note("Include the full path, for example http://localhost:8080/v1.")
                    openai_base_url = (
                        typer.prompt("Base URL", default=openai_base_url).strip()
                        or openai_base_url
                    )
                openai_coder_model = (
                    typer.prompt("Coder model", default=openai_coder_model).strip()
                    or openai_coder_model
                )
                openai_planner_model = (
                    typer.prompt("Planner model", default=openai_planner_model).strip()
                    or openai_planner_model
                )
                needs_key = endpoint == "openai" or _confirm(
                    "Does this endpoint require an API key?", default=True
                )
                if needs_key:
                    key = _prompt_secret(
                        "API key",
                        secret_default("OPENFACTORY_OPENAI_API_KEY"),
                        hints=[
                            "Create a key in your provider's dashboard "
                            "(for OpenAI: https://platform.openai.com/api-keys).",
                            "Stored as OPENFACTORY_OPENAI_API_KEY in .env, not in the sandbox.",
                        ],
                        optional=True,
                    )
                    if key:
                        os.environ["OPENFACTORY_OPENAI_API_KEY"] = key
                        model_label = f"{openai_coder_model} via {openai_base_url}"
                    else:
                        fake = True
                        model_label = "Built-in demo agent (no key)"
                        console.print(
                            "[yellow]No key entered - using the demo agent. "
                            f"Add OPENFACTORY_OPENAI_API_KEY to {env_path.name} and re-run setup.[/yellow]"
                        )
                else:
                    os.environ["OPENFACTORY_OPENAI_API_KEY"] = "not-needed"
                    model_label = f"{openai_coder_model} via {openai_base_url}"

        _section(
            "Repository",
            "Choose where OpenFactory works and whether it opens real pull requests.",
        )
        repo_default = "github" if repo or repo_connector == "github" else "fixture"
        repo_preset = _select(
            "Repository setup",
            [
                _Choice("fixture", "Demo repository", "bundled; no GitHub account"),
                _Choice("github", "GitHub", "real pull requests; needs a token"),
                _Choice("auto", "Decide per run", "GitHub when a repo is set"),
            ],
            default=repo_default,
        )
        if repo_preset == "fixture":
            repo_connector = "fixture"
            repo = None
            branch = None
            pr_review = False
            repo_label = "Demo repository"
        else:
            repo_connector = repo_preset
            if not repo:
                detected = _github_repo_from_git(target) or _github_repo_from_git(Path.cwd())
                if detected:
                    repo_choice = _select(
                        "Default repository",
                        [
                            _Choice(detected, f"Use {detected}", "detected from git"),
                            _Choice("__other__", "Enter another repository"),
                            _Choice("__none__", "No default", "choose per run"),
                        ],
                        default=detected,
                    )
                    if repo_choice == "__other__":
                        repo = (
                            typer.prompt("Repository (owner/name)", default=detected).strip()
                            or None
                        )
                    elif repo_choice == "__none__":
                        repo = None
                    else:
                        repo = repo_choice
                else:
                    _note(
                        "Use the owner/name from the repository URL, e.g. "
                        "github.com/acme/widgets -> acme/widgets."
                    )
                    repo = (
                        typer.prompt(
                            "Default GitHub repository (owner/name, blank for per-run)",
                            default="",
                        ).strip()
                        or None
                    )
            if repo:
                detected_branch = _current_branch(target) or _current_branch(Path.cwd())
                branch_values = list(
                    dict.fromkeys(
                        value for value in (detected_branch, "main", "master") if value
                    )
                )
                branch_choices = [
                    _Choice(
                        value,
                        value,
                        "current branch" if value == detected_branch else "",
                    )
                    for value in branch_values
                ]
                branch_choices.append(_Choice("__other__", "Other branch"))
                branch_choice = _select(
                    "Base branch",
                    branch_choices,
                    default=detected_branch or "main",
                )
                branch = (
                    typer.prompt("Branch name", default="main").strip() or None
                    if branch_choice == "__other__"
                    else branch_choice
                )
            else:
                branch = None
            if repo:
                token = _prompt_secret(
                    "GitHub token (Contents + Pull requests)",
                    secret_default("OPENFACTORY_GITHUB_TOKEN"),
                    hints=[
                        "GitHub -> Settings -> Developer settings -> Personal access tokens "
                        "-> Fine-grained tokens -> Generate new token.",
                        "Grant access to the repository above with Contents read/write, "
                        "Pull requests read/write, and Metadata read.",
                        "Classic tokens need the 'repo' scope. "
                        "Stored as OPENFACTORY_GITHUB_TOKEN in .env, not in the sandbox.",
                    ],
                    optional=True,
                )
                if token:
                    os.environ["OPENFACTORY_GITHUB_TOKEN"] = token
                    repo_label = f"GitHub - {repo}"
                else:
                    console.print(
                        "[yellow]No token entered - using the demo repository for now. "
                        f"Add OPENFACTORY_GITHUB_TOKEN to {env_path.name} and re-run setup for GitHub.[/yellow]"
                    )
                    repo_connector = "fixture"
                    repo = None
                    branch = None
                    repo_label = "Demo repository (no token)"
            else:
                repo_label = "Choose a repository per run"

        if repo:
            _section("Review", "Choose what happens when a pull request is ready.")
            pr_review = _confirm("Pause for review before merging?", default=pr_review)
        else:
            pr_review = False

        _section("Network", "Local ports for the API and cockpit.")
        if _interactive() and (
            not _port_available(api_port) or not _port_available(cockpit_port)
        ):
            _note("A default port is already in use; choose custom ports below.")
            use_default_ports = False
        else:
            use_default_ports = _confirm(
                f"Use default ports ({api_port} / {cockpit_port})?",
                default=True,
            )
        if not use_default_ports:
            api_port = typer.prompt("Backend port", default=api_port, type=int)
            cockpit_port = typer.prompt("Cockpit port", default=cockpit_port, type=int)

        _section("Summary", "Confirm the setup before files are written.")
        summary = Table(show_header=False, box=None, padding=(0, 2))
        summary.add_column(style="dim", no_wrap=True)
        summary.add_column(style="bold")
        summary.add_row("Project", name or target.name or "openfactory")
        summary.add_row("Location", str(target))
        summary.add_row("Model", model_label)
        summary.add_row("Repository", repo_label)
        summary.add_row(
            "Pull requests",
            "Pause for review" if repo and pr_review else "Merge automatically"
            if repo
            else "Not used for this repository",
        )
        summary.add_row("Ports", f"{api_port} (API) / {cockpit_port} (cockpit)")
        console.print(summary)
        if not _confirm("Create this configuration?", default=True):
            console.print("[yellow]Cancelled; nothing was written.[/yellow]")
            raise typer.Exit(1)

    manifest = Manifest(
        project=ProjectConfig(name=name or target.name or "openfactory"),
        runtime=RuntimeConfig(env="dev", api_port=api_port, cockpit_port=cockpit_port),
        agent=AgentConfig(fake=fake, ask=True),
        models=ModelsConfig(
            connector=model_connector,
            zen_base_url=zen_base_url,
            zen_coder_model=zen_coder_model,
            zen_planner_model=zen_planner_model,
            openai_base_url=openai_base_url,
            openai_coder_model=openai_coder_model,
            openai_planner_model=openai_planner_model,
        ),
        repository=RepositoryConfig(
            connector=repo_connector,
            default=repo,
            default_branch=branch,
            pr_review=pr_review,
        ),
        sandbox=SandboxConfig(image=sandbox_image),
        plugins=PluginsConfig(path="./openfactory_plugins"),
    )
    secrets = {
        "LITELLM_MASTER_KEY": os.getenv("LITELLM_MASTER_KEY")
        or existing.get("LITELLM_MASTER_KEY", "sk-openfactory-master"),
        "OPENCODE_API_KEY": secret_default("OPENCODE_API_KEY"),
        "OPENFACTORY_OPENAI_API_KEY": secret_default("OPENFACTORY_OPENAI_API_KEY"),
        "OPENFACTORY_GITHUB_TOKEN": secret_default("OPENFACTORY_GITHUB_TOKEN"),
    }
    save_manifest(manifest, manifest_path)
    write_env(env_path, manifest, secrets=secrets)
    gateway = _render_gateway(manifest, target)
    plugin_dir = target / manifest.plugins.path
    plugin_dir.mkdir(parents=True, exist_ok=True)
    readme = plugin_dir / "README.md"
    if not readme.exists():
        readme.write_text(PLUGIN_README, encoding="utf-8")

    stack = _ensure_stack_files(target)

    console.print(
        Panel.fit(
            f"[green]Wrote[/green] {manifest_path.name}, {env_path.name}, {gateway.relative_to(target)}\n"
            f"Connector plugins: [cyan]{plugin_dir.relative_to(target)}[/cyan]\n"
            f"Compose stack: [cyan]{'ready' if (target / 'compose.yaml').is_file() else 'not found'}[/cyan]\n\n"
            "Next:\n"
            "  [bold]openfactory up[/bold]        start the stack\n"
            "  [bold]openfactory status[/bold]    check health\n"
            "  [bold]openfactory doctor[/bold]    diagnose prerequisites",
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
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    stack = _ensure_stack_files(target)
    if not (target / "compose.yaml").is_file():
        console.print(
            "[red]compose.yaml is missing.[/red] Run `openfactory init` from the "
            "OpenFactory checkout, or copy the Compose stack into this directory."
        )
        raise typer.Exit(1)
    gateway = _render_gateway(manifest, target)
    console.print(f"[dim]rendered[/dim] {gateway.relative_to(target)}")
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
            ["docker", "compose", "ps", "--format", "json"],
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
    if health:
        console.print(f"[green]backend healthy[/green] (v{health.get('version')}, fake_agent={health.get('fake_agent')})")
        try:
            pending = httpx.get(f"{base}/api/interrupts", params={"status": "pending"}, timeout=2.0)
            if pending.status_code == 200:
                count = len(pending.json())
                style = "yellow" if count else "green"
                console.print(f"[{style}]{count} pending decision(s)[/{style}]")
        except httpx.HTTPError:
            pass
    else:
        console.print(f"[yellow]backend not reachable at {base}[/yellow]")


@app.command()
def doctor() -> None:
    """Check Docker, git, configuration, credentials, and running services."""
    checks: list[tuple[str, str, str]] = []

    def add(level: str, name: str, detail: str) -> None:
        checks.append((level, name, detail))

    target = Path.cwd()
    for binary in ("docker", "git"):
        add("ok" if shutil.which(binary) else "fail", binary, shutil.which(binary) or "not on PATH")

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
        add("ok", MANIFEST_NAME, "present")
    except (FileNotFoundError, ValueError) as exc:
        add("fail", MANIFEST_NAME, str(exc))

    if (target / ".env").is_file():
        add("ok", ".env", "present")
    else:
        add("fail", ".env", "missing (run `openfactory init`)")

    if (target / "compose.yaml").is_file():
        add("ok", "compose stack", "present")
    else:
        add("fail", "compose stack", "missing (run `openfactory init`)")

    if manifest:
        settings = get_settings()
        if manifest.agent.fake:
            add("warn", "agent", "deterministic fake (set --real for OpenCode)")
        else:
            key = (
                settings.opencode_api_key
                if manifest.models.connector in {"opencode-zen", "opencode-go"}
                else settings.openai_api_key
            )
            add("ok" if key else "fail", "model key", "configured" if key else "missing")
        if manifest.repository.connector == "github" or manifest.repository.default:
            token = settings.github_token
            add("ok" if token else "fail", "github token", "configured" if token else "missing")
        fixture = target / "fixtures" / "demo-repo"
        add("ok" if fixture.is_dir() else "warn", "fixture repo", str(fixture))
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
            directory = target / "openfactory_plugins"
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
            "in openfactory.yaml/.env."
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
        "docker/litellm/config.yaml"
    ),
) -> None:
    """Render the LiteLLM gateway config for a model connector."""
    settings = get_settings()
    load_plugins(settings)
    if connector:
        settings = settings.model_copy(update={"model_connector": connector})
    try:
        content = render_litellm_config(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    console.print(
        f"[green]wrote[/green] {output} [dim](connector: {settings.model_connector})[/dim]"
    )
