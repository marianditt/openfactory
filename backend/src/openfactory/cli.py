"""`openfactory` CLI: stack lifecycle, diagnostics, scaffolds.

The CLI only owns the factory lifecycle: `openfactory up` bootstraps the
generated state (manifest, env, Compose stack) when it is missing and then
starts or updates the stack; `openfactory down` stops it. Everything else —
connecting a repository, choosing the agent runtime, picking models — happens
in the cockpit, never here.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import httpx
import typer
from rich.console import Console
from rich.panel import Panel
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
    Manifest,
    ProjectConfig,
    load_manifest,
    save_manifest,
    write_env,
)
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
    help="OpenFactory — a cockpit-driven factory for agentic software development.",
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
        # Nothing there yet; up creates it as the invoking user.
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
    for path in (
        state,
        data,
        data / "postgres",
        state / "skills",
        state / "openfactory_plugins",
    ):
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
            "openfactory up again)[/dim]"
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
    # it on every up lets new Compose requirements reach existing projects.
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


def _reconcile_sandbox_network(manifest: Manifest, cwd: Path, env: dict[str, str]) -> None:
    """Recreate the sandbox network when its config no longer matches.

    Docker cannot flip an existing network's `internal` flag in place. Older
    installs created `openfactory-sandbox` as internal; the current setup needs
    egress so the (single) sandbox can download packages. When a stale config is
    detected, we stop the stack if needed, recreate the network, and let `up`
    bring everything back — so upgrades self-heal without manual docker commands.
    Data/settings in .openfactory are preserved.
    """
    docker = shutil.which("docker")
    if docker is None:
        return
    name = manifest.sandbox.network
    inspect = _run_cmd([docker, "network", "inspect", name, "--format", "{{.Internal}}"], timeout=20)
    if inspect.returncode != 0:
        return  # missing or unreachable; compose up will create it
    internal = inspect.stdout.strip().lower() == "true"
    if not internal:
        return

    attached = _run_cmd(
        [docker, "network", "inspect", name, "--format", "{{len .Containers}}"],
        timeout=20,
    )
    count = (attached.stdout or "0").strip()
    if count not in {"0", "<no value>"}:
        # The network is in use (usually by the running stack). Bring the stack
        # down so we can recreate the network cleanly, then continue with up.
        console.print(
            f"[dim]upgrading sandbox network[/dim] {name} [dim](restarting stack to apply network change)[/dim]"
        )
        _run_cmd([*_compose_base(cwd), "down", "--remove-orphans"], cwd=cwd, env=env, timeout=180)

    removed = _run_cmd([docker, "network", "rm", name], timeout=20)
    if removed.returncode == 0:
        console.print(
            f"[dim]recreated sandbox network[/dim] {name} [dim](egress enabled for package downloads)[/dim]"
        )
        return

    # If removal still failed (some stray container attached), report clearly.
    attached2 = _run_cmd(
        [docker, "network", "inspect", name, "--format", "{{len .Containers}}"],
        timeout=20,
    )
    count2 = (attached2.stdout or "0").strip()
    if count2 not in {"0", "<no value>"}:
        console.print(
            f"[yellow]sandbox network {name} needs upgrade but is still in use by "
            "other containers. Run `openfactory reset` (or stop the containers using it) "
            "and then `openfactory up`.[/yellow]"
        )
    else:
        console.print(
            f"[yellow]could not refresh sandbox network {name}:[/yellow] "
            f"{(removed.stderr or removed.stdout).strip()}"
        )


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
    """Build (or refresh) the sandbox image so `up` always runs the current one.

    The build is cached by Docker, so the common no-change case is fast, while
    Dockerfile/tooling updates (e.g. adding make / package managers) are picked
    up automatically on `openfactory up` without manual docker commands.
    """
    if stack is None:
        return
    image = manifest.sandbox.image
    context = stack / "docker" / "sandbox"
    if not (context / "Dockerfile").is_file():
        inspect = subprocess.run(
            ["docker", "image", "inspect", image],
            capture_output=True,
            text=True,
            check=False,
        )
        if inspect.returncode == 0:
            return
        console.print(
            f"[yellow]sandbox image {image} is missing and no Dockerfile was found.[/yellow]"
        )
        return
    console.print(f"[dim]ensuring sandbox image[/dim] {image}")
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
    on the next run; editing the manifest requires re-running `up`.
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
    """Read simple KEY=VALUE lines so re-running up preserves existing secrets."""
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


def _health(base: str) -> dict | None:
    try:
        response = httpx.get(f"{base}/api/health", timeout=2.0)
        if response.status_code == 200:
            return response.json()
    except httpx.HTTPError:
        return None
    return None


# ── verification helpers: presets, connection checks, and state ──────────────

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


def _project_name(target: Path) -> str:
    cleaned = "".join(
        ch if ch.isalnum() or ch in "-_" else "-" for ch in target.resolve().name
    )
    return cleaned.strip("-").lower() or "openfactory"


def _bootstrap_factory(target: Path) -> Manifest:
    """Create the generated manifest and env on first use; keep them otherwise.

    A factory boots disconnected: the default manifest has no repository and
    the `.env` has no runtime credential. The cockpit is the only place that
    connects either one. On later runs the files are left alone so a restart
    cannot silently revert a cockpit choice.
    """
    manifest_path = target / MANIFEST
    if manifest_path.is_file():
        try:
            manifest = load_manifest(manifest_path)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1) from exc
    else:
        if (target / "openfactory.yaml").is_file():
            console.print(
                "[yellow]Found a legacy root openfactory.yaml.[/yellow] "
                f"Move it into {STATE_DIR_NAME}/ or run `openfactory up` to start "
                "a fresh factory."
            )
        manifest = Manifest(project=ProjectConfig(name=_project_name(target)))
        save_manifest(manifest, manifest_path)
        console.print(f"[dim]created[/dim] {manifest_path.relative_to(target)}")

    env_path = target / ENV_PATH
    if not env_path.is_file():
        write_env(env_path, manifest)
        console.print(f"[dim]created[/dim] {env_path.relative_to(target)}")
    return manifest


@app.command()
def up(
    foreground: Annotated[bool, typer.Option("--foreground", "-f", help="Run attached")] = False,
    build: Annotated[bool, typer.Option("--build/--no-build")] = True,
) -> None:
    """Initialize, start, or update the factory stack.

    On first run this writes the generated manifest and `.env`, then starts
    the stack. The factory comes up disconnected: connect a repository and an
    agent runtime in the cockpit to activate it.
    """
    target = Path.cwd()
    # Pre-create the bind-mount host paths as the invoking user so Docker
    # never auto-creates them root-owned.
    _ensure_state_dir(target)
    manifest = _bootstrap_factory(target)
    stack = _ensure_stack_files(target)
    if not (target / COMPOSE_PATH).is_file():
        console.print(
            f"[red]{COMPOSE_PATH} is missing.[/red] Run `openfactory up` from the "
            "OpenFactory checkout, or copy the Compose stack into this project."
        )
        raise typer.Exit(1)
    gateway = _render_gateway(manifest, target)
    console.print(f"[dim]rendered[/dim] {gateway.relative_to(target)}")
    for skill in _render_agent_skills(manifest, target):
        console.print(f"[dim]rendered[/dim] {skill.relative_to(target)}")
    compose_env = _compose_env(manifest, stack)
    _reconcile_sandbox_network(manifest, target, compose_env)
    _ensure_sandbox_image(manifest, stack)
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
        console.print(
            "[dim]The factory is disconnected until you connect a repository and "
            "an agent runtime in the cockpit.[/dim]"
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
        add("fail", str(ENV_PATH), "missing (run `openfactory up`)")

    if (target / COMPOSE_PATH).is_file():
        add("ok", "compose stack", str(COMPOSE_PATH))
    else:
        add("fail", "compose stack", "missing (run `openfactory up`)")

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

        # The plan workflow's agent rides its own alias; a broken planner
        # binding would otherwise surface only on the first plan run.
        planner_level, planner_detail = _verify_gateway(
            settings.litellm_base_url,
            settings.litellm_master_key,
            from_manifest.planner_model.split("/")[-1],
        )
        add(planner_level, "planner connection", planner_detail)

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


def _run_cmd(command: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            cwd=cwd or Path.cwd(),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(command, 1, "", str(exc))


_OF_COMPOSE_SERVICES = {"litellm-db", "litellm", "backend", "cockpit"}


def _discover_compose_project(target: Path) -> str | None:
    """Find a running OpenFactory stack when the generated Compose file is gone.

    `reset` must shut the factory down before deleting its state. A previous
    reset (or a deleted `.openfactory/`) can leave containers running with no
    Compose file to drive `compose down`; their labels still identify the
    project, so use those to stop the stack instead of orphaning it.
    """
    docker = shutil.which("docker")
    if docker is None:
        return None
    listed = _run_cmd(
        [docker, "ps", "-aq", "--filter", "label=com.docker.compose.project"],
        timeout=30,
    )
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    matches: list[tuple[str, str]] = []
    for container_id in ids:
        inspected = _run_cmd(
            [
                docker,
                "inspect",
                container_id,
                "--format",
                '{{index .Config.Labels "com.docker.compose.project"}}|'
                '{{index .Config.Labels "com.docker.compose.service"}}|'
                '{{index .Config.Labels "com.docker.compose.project.working_dir"}}',
            ],
            timeout=20,
        )
        parts = inspected.stdout.strip().split("|")
        if len(parts) < 2:
            continue
        project, service = parts[0].strip(), parts[1].strip()
        workdir = parts[2].strip() if len(parts) > 2 else ""
        if project and service in _OF_COMPOSE_SERVICES:
            matches.append((project, workdir))

    for project, workdir in matches:
        try:
            if workdir and Path(workdir).resolve() == target.resolve():
                return project
        except OSError:
            continue
    return matches[0][0] if matches else None


def _docker_cleanup(target: Path, *, keep_data: bool) -> None:
    """Best-effort removal of OpenFactory Docker artifacts.

    Removes the Compose stack (containers, networks, volumes, images) for this
    project, then removes OpenFactory-managed sandbox containers/images/network
    that may live outside the Compose project.
    """
    docker = shutil.which("docker")
    if docker is None:
        console.print("[yellow]docker not found; skipping Docker cleanup.[/yellow]")
        return

    manifest = _try_manifest(target)
    stack = _stack_root()
    compose_env = _compose_env(manifest, stack) if manifest else dict(os.environ)
    project_name = manifest.project.name if manifest else _project_name(target)
    compose_file = target / COMPOSE_PATH
    compose_base: list[str] | None = None
    if compose_file.is_file():
        compose_base = _compose_base(target)
    else:
        # State may already be gone from an earlier reset. Recover the running
        # project from container labels and drive the in-tree Compose file so
        # shutdown never depends on generated files that reset deletes.
        discovered = _discover_compose_project(target)
        if discovered:
            project_name = discovered
            if stack and (stack / "compose.yaml").is_file():
                compose_env = dict(compose_env)
                compose_env["OPENFACTORY_PROJECT_NAME"] = discovered
                compose_env["OPENFACTORY_BACKEND_CONTEXT"] = str(stack / "backend")
                compose_env["OPENFACTORY_COCKPIT_CONTEXT"] = str(stack / "cockpit")
                # Compose interpolates ${PWD} for host bind mounts; subprocess
                # does not update PWD when it changes the working directory.
                compose_env["PWD"] = str(target)
                compose_base = [
                    "docker",
                    "compose",
                    "-p",
                    discovered,
                    "-f",
                    str(stack / "compose.yaml"),
                    "--project-directory",
                    str(target),
                ]
    if compose_base:
        args = [*compose_base, "down", "--remove-orphans", "--rmi", "all"]
        if not keep_data:
            args.append("--volumes")
        result = _run_cmd(args, cwd=target, env=compose_env, timeout=180)
        if result.returncode == 0:
            console.print("[dim]removed Compose stack (containers/networks/volumes/images)[/dim]")
        else:
            detail = (result.stderr or result.stdout).strip()
            console.print(f"[yellow]compose cleanup incomplete:[/yellow] {detail or 'unknown error'}")

    # Remove any remaining OpenFactory containers — Compose services are labelled
    # too, so this also catches a stack whose generated Compose file is gone.
    listed = _run_cmd(
        [docker, "ps", "-aq", "--filter", "label=openfactory.managed=true"],
        timeout=30,
    )
    ids = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
    image_ids: set[str] = set()
    for container_id in ids:
        inspected = _run_cmd(
            [docker, "inspect", container_id, "--format", "{{.Image}}"], timeout=20
        )
        image_id = inspected.stdout.strip()
        if image_id:
            image_ids.add(image_id)
    if ids:
        removed = _run_cmd([docker, "rm", "-f", *ids], timeout=60)
        if removed.returncode == 0:
            console.print(f"[dim]removed {len(ids)} OpenFactory-managed container(s)[/dim]")
        else:
            console.print(f"[yellow]could not remove managed containers:[/yellow] {(removed.stderr or removed.stdout).strip()}")

    # Compose networks are labelled as managed, so remove both the explicit
    # sandbox name (legacy installs) and any labelled network still present.
    network = manifest.sandbox.network if manifest else "openfactory-sandbox"
    labelled = _run_cmd(
        [docker, "network", "ls", "-q", "--filter", "label=openfactory.managed=true"],
        timeout=30,
    )
    network_names = {
        line.strip() for line in labelled.stdout.splitlines() if line.strip()
    }
    for net in {network, "openfactory-sandbox", *network_names}:
        result = _run_cmd([docker, "network", "rm", net], timeout=30)
        if result.returncode == 0:
            console.print(f"[dim]removed Docker network {net}[/dim]")

    # Sandbox image is local-only; backend/cockpit images carry the same label
    # so they are removed even when Compose could not drive the shutdown.
    image = manifest.sandbox.image if manifest else "openfactory-sandbox:dev"
    labelled_images = _run_cmd(
        [docker, "images", "-q", "--filter", "label=openfactory.managed=true"],
        timeout=30,
    )
    image_refs = {
        line.strip() for line in labelled_images.stdout.splitlines() if line.strip()
    }
    legacy = {
        image,
        "openfactory-sandbox:dev",
        # Older split-sandbox images (safe to remove if present).
        "openfactory-agent:dev",
        "openfactory-gate:dev",
        "openfactory-egress:dev",
        *image_ids,
        *image_refs,
    }
    for img in legacy:
        result = _run_cmd([docker, "image", "rm", "-f", img], timeout=60)
        if result.returncode == 0:
            console.print(f"[dim]removed Docker image {img}[/dim]")

    # Compose project named volumes may remain when compose file is missing.
    if not keep_data:
        project = (
            "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in project_name)
            .strip("-")
            .lower()
            or "openfactory"
        )
        vols = _run_cmd(
            [docker, "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"],
            timeout=30,
        )
        vol_ids = [line.strip() for line in vols.stdout.splitlines() if line.strip()]
        if vol_ids:
            removed = _run_cmd([docker, "volume", "rm", "-f", *vol_ids], timeout=60)
            if removed.returncode == 0:
                console.print(f"[dim]removed {len(vol_ids)} Docker volume(s)[/dim]")


@app.command()
def reset(
    force: Annotated[
        bool, typer.Option("--force", "-f", help="Delete without confirmation")
    ] = False,
    keep_data: Annotated[
        bool,
        typer.Option("--keep-data", help="Keep runtime data and workspaces"),
    ] = False,
    docker: Annotated[
        bool,
        typer.Option("--docker/--no-docker", help="Also remove OpenFactory Docker containers, networks, volumes, and images"),
    ] = True,
) -> None:
    """Delete generated configuration, runtime state, and Docker artifacts."""
    target = Path.cwd()
    state_dir = target / STATE_DIR
    if not state_dir.exists() and not docker:
        console.print(
            f"[dim]Nothing to reset: {STATE_DIR_NAME}/ does not exist.[/dim]"
        )
        return
    if not force:
        parts = [f"configuration{' and runtime data' if not keep_data else ''} under {STATE_DIR_NAME}/"]
        if docker:
            parts.append("OpenFactory Docker containers/networks/volumes/images")
        what = " and ".join(parts)
        if not typer.confirm(f"Delete {what}?", default=False):
            console.print("[yellow]Cancelled.[/yellow]")
            raise typer.Exit(1)

    if docker:
        _docker_cleanup(target, keep_data=keep_data)

    if not state_dir.exists():
        console.print(f"[dim]No {STATE_DIR_NAME}/ directory to remove.[/dim]")
        console.print("Run [bold]openfactory up[/bold] to set up again.")
        return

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
    console.print("Run [bold]openfactory up[/bold] to set up again.")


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
