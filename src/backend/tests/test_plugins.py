"""The plugin registry: a connector dropped into the plugin path is imported
and registered on demand.
"""

from __future__ import annotations

from pathlib import Path

from openfactory.config import Settings
from openfactory.connectors.issues import available_issue_trackers
from openfactory.connectors.plugins import load_plugins


def test_a_plugin_can_register_a_connector(tmp_path: Path) -> None:
    plugins = tmp_path / "plugins"
    plugins.mkdir()
    (plugins / "demo.py").write_text(
        "from openfactory.connectors import register_issue_tracker\n"
        "class DemoTracker: ...\n"
        'register_issue_tracker("demo-plugin", DemoTracker)\n',
        encoding="utf-8",
    )

    load_plugins(Settings(_env_file=None, plugin_path=plugins))

    assert "demo-plugin" in available_issue_trackers()
