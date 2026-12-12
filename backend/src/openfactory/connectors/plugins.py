"""Load local connector plugins.

`openfactory add connector` scaffolds a Python file into
`.openfactory/openfactory_plugins/`.
Each file registers itself on import, so the backend only needs to load the
directory once at startup. Built-in connectors live in this package; plugins use
the same registry.
"""

from __future__ import annotations

import importlib.util
import logging
import sys
from pathlib import Path

from ..config import Settings

logger = logging.getLogger(__name__)
_LOADED: set[Path] = set()


def load_plugins(settings: Settings) -> list[Path]:
    """Import every `*.py` plugin in the configured directory. Idempotent."""
    directory = settings.plugin_path
    if not directory.is_dir():
        return []

    loaded: list[Path] = []
    for path in sorted(directory.glob("*.py")):
        if path.name.startswith("_"):
            continue
        resolved = path.resolve()
        if resolved in _LOADED:
            continue
        module_name = f"openfactory_plugin_{resolved.stem}"
        spec = importlib.util.spec_from_file_location(module_name, resolved)
        if spec is None or spec.loader is None:
            logger.warning("could not load plugin %s", resolved)
            continue
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:  # noqa: BLE001 - a broken plugin must not kill the backend
            logger.exception("plugin failed to load: %s", resolved)
            continue
        _LOADED.add(resolved)
        loaded.append(resolved)
        logger.info("loaded connector plugin %s", resolved.name)
    return loaded
