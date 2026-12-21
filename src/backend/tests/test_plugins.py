"""The plugin registry: a model connector dropped into the plugin path is
imported and registered on demand.
"""

from __future__ import annotations

from pathlib import Path

from openfactory.config import Settings
from openfactory.connectors.models import get_model_connector
from openfactory.connectors.plugins import load_plugins


def test_a_plugin_can_register_a_model_connector(tmp_path: Path) -> None:
    # given a plugin that registers a connector, on the plugin path
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "demo.py").write_text(
        """
from dataclasses import dataclass
from openfactory.connectors.models import register_model_connector

@dataclass
class DemoConnector:
    name: str = "demo-plugin"
    description: str = "demo"

register_model_connector(DemoConnector())
""",
        encoding="utf-8",
    )
    settings = Settings(_env_file=None, plugin_path=plugins)

    # when the plugins load
    load_plugins(settings)

    # then the connector is resolvable by name
    assert get_model_connector("demo-plugin").description == "demo"
