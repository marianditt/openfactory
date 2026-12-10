"""`openfactory` command line.

Milestone 0 exposes model-connector rendering plus a convenience server command.
Milestone 1 grows this into the full setup wizard.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from . import __version__
from .config import get_settings
from .connectors.models import available_model_connectors, render_litellm_config

app = typer.Typer(
    name="openfactory",
    help="OpenFactory — an operating system for agentic software development.",
    no_args_is_help=True,
)
models_app = typer.Typer(name="models", help="Inspect and render model connectors.", no_args_is_help=True)
app.add_typer(models_app)

console = Console()


@app.command()
def version() -> None:
    """Print the OpenFactory version."""
    console.print(f"openfactory {__version__}")


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Run the backend API (and the in-process worker)."""
    import uvicorn

    uvicorn.run("openfactory.api.app:app", host=host, port=port, reload=reload)


@models_app.command("connectors")
def list_connectors() -> None:
    """List available model connectors."""
    table = Table(title="Model connectors")
    table.add_column("name", style="cyan", no_wrap=True)
    table.add_column("description")
    for name, connector in sorted(available_model_connectors().items()):
        table.add_row(name, connector.description)
    console.print(table)


@models_app.command("render")
def render(
    connector: Annotated[str | None, typer.Option(help="Model connector name")] = None,
    output: Annotated[
        Path, typer.Option(help="Where to write the LiteLLM config")
    ] = Path("docker/litellm/config.yaml"),
) -> None:
    """Render the LiteLLM gateway config for a model connector."""
    settings = get_settings()
    if connector:
        settings = settings.model_copy(update={"model_connector": connector})
    try:
        content = render_litellm_config(settings)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    console.print(f"[green]wrote[/green] {output} [dim](connector: {settings.model_connector})[/dim]")
