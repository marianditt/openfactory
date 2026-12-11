"""`openfactory` CLI: guided setup, stack lifecycle, diagnostics, scaffolds.

The CLI wraps Docker Compose so a new user can go from nothing to a running
factory, and it renders the LiteLLM gateway config from a connector + manifest.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.panel import Panel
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


def _choose(
    prompt: str,
    choices: list[str],
    default: str,
    hints: dict[str, str] | None = None,
) -> str:
    console.print(f"[bold]{prompt}[/bold] ({', '.join(choices)})")
    if hints:
        for choice in choices:
            if choice in hints:
                console.print(f"  [cyan]{choice}[/cyan] [dim]{hints[choice]}[/dim]")
    value = typer.prompt("choice", default=default).strip().lower()
    if value not in choices:
        console.print(f"[red]choose one of: {', '.join(choices)}[/red]")
        raise typer.Exit(1)
    return value


def _prompt_secret(
    label: str,
    default: str = "",
    hints: str | list[str] | None = None,
) -> str:
    if default:
        console.print(f"[dim]{label} is already set; keeping the existing value.[/dim]")
        return default
    if hints:
        _note(hints)
    value = typer.prompt(label, hide_input=True, default="", show_default=False)
    return value.strip()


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
        str, typer.Option(help="Model connector (opencode-zen or openai-compatible)")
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

    if not yes:
        if not name:
            _note(
                "Used as the project and Compose stack name; a short slug like 'acme-api' works well."
            )
            name = typer.prompt("Project name", default=target.name or "openfactory")
        model_connector = _choose(
            "Model connector",
            ["opencode-zen", "openai-compatible"],
            model_connector,
            hints={
                "opencode-zen": "OpenCode Console models; needs an OpenCode API key.",
                "openai-compatible": (
                    "Any OpenAI-compatible endpoint (OpenAI, Ollama, vLLM); needs a base URL + key."
                ),
            },
        )
        repo_connector = _choose(
            "Repository connector",
            ["auto", "fixture", "github"],
            repo_connector,
            hints={
                "auto": "GitHub when a repo is set, otherwise the bundled demo repo.",
                "fixture": "Bundled local demo repo; no GitHub account needed.",
                "github": "Open real pull requests on GitHub; needs a token.",
            },
        )
        if repo_connector in {"github", "auto"}:
            _note(
                "Use the owner/name from the repository URL, e.g. "
                "github.com/acme/widgets -> acme/widgets. Leave blank to pick a repo per run."
            )
            repo = repo or typer.prompt(
                "Default GitHub repository (owner/name, blank to leave per-run)", default=""
            ).strip() or None
            if repo:
                _note("The branch pull requests target; usually 'main' (older repos use 'master').")
                branch = branch or typer.prompt("Default base branch", default="main").strip() or None
        _note(
            "The fake agent makes deterministic edits without calling a model. "
            "Choose no to use a real model and provide a key."
        )
        fake = typer.confirm("Use the deterministic fake agent (no model key needed)?", default=fake)
        if repo_connector == "fixture":
            pr_review = False
        else:
            _note(
                "Yes pauses each pull request in the cockpit for your approval; "
                "no merges automatically."
            )
            pr_review = typer.confirm(
                "Pause for review before merging a pull request?", default=pr_review
            )
        if not fake and model_connector == "opencode-zen":
            os.environ.setdefault(
                "OPENCODE_API_KEY",
                _prompt_secret(
                    "OpenCode Zen API key",
                    secret_default("OPENCODE_API_KEY"),
                    hints=[
                        "Sign in at https://opencode.ai/console and add credits (Billing).",
                        "Open the account menu (top right) -> Account -> Personal API keys -> Add API key.",
                        "Copy the key into OPENCODE_API_KEY; it is stored in .env, not in the sandbox.",
                    ],
                ),
            )
        if not fake and model_connector == "openai-compatible":
            os.environ.setdefault(
                "OPENFACTORY_OPENAI_API_KEY",
                _prompt_secret(
                    "OpenAI-compatible API key",
                    secret_default("OPENFACTORY_OPENAI_API_KEY"),
                    hints=[
                        "Create a key in your provider's dashboard "
                        "(for OpenAI: https://platform.openai.com/api-keys).",
                        "For a non-OpenAI endpoint, set models.openai_base_url in openfactory.yaml.",
                        "Stored as OPENFACTORY_OPENAI_API_KEY in .env, not in the sandbox.",
                    ],
                ),
            )
        if repo_connector == "github" or (repo_connector == "auto" and repo):
            os.environ.setdefault(
                "OPENFACTORY_GITHUB_TOKEN",
                _prompt_secret(
                    "GitHub token (repo + pull request scope)",
                    secret_default("OPENFACTORY_GITHUB_TOKEN"),
                    hints=[
                        "GitHub -> Settings -> Developer settings -> Personal access tokens "
                        "-> Fine-grained tokens -> Generate new token.",
                        "Grant access to the repository above with Contents read/write, "
                        "Pull requests read/write, and Metadata read.",
                        "Classic tokens need the 'repo' scope. "
                        "Stored as OPENFACTORY_GITHUB_TOKEN in .env, not in the sandbox.",
                    ],
                ),
            )
        _note("Local ports for the backend and cockpit; change them if the defaults are taken.")
        api_port = typer.prompt("Backend port", default=api_port, type=int)
        cockpit_port = typer.prompt("Cockpit port", default=cockpit_port, type=int)

    manifest = Manifest(
        project=ProjectConfig(name=name or target.name or "openfactory"),
        runtime=RuntimeConfig(env="dev", api_port=api_port, cockpit_port=cockpit_port),
        agent=AgentConfig(fake=fake, ask=True),
        models=ModelsConfig(connector=model_connector),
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
    args = ["up"]
    if build:
        args.append("--build")
    if not foreground:
        args.append("-d")
    code = _compose(args, cwd=target, env=_compose_env(manifest, stack))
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
                if manifest.models.connector == "opencode-zen"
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
