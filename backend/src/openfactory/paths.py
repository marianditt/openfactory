"""Canonical locations for files OpenFactory generates inside a project.

Keeping every generated artifact under ``.openfactory/`` means a project can be
reset by deleting one directory, and the whole directory can be gitignored.
"""

from __future__ import annotations

from pathlib import Path

STATE_DIR_NAME = ".openfactory"
STATE_DIR = Path(STATE_DIR_NAME)
MANIFEST_NAME = "openfactory.yaml"
MANIFEST_PATH = STATE_DIR / MANIFEST_NAME
ENV_NAME = ".env"
ENV_PATH = STATE_DIR / ENV_NAME
COMPOSE_NAME = "compose.yaml"
COMPOSE_PATH = STATE_DIR / COMPOSE_NAME
GATEWAY_PATH = STATE_DIR / "docker" / "litellm" / "config.yaml"
PLUGINS_PATH = STATE_DIR / "openfactory_plugins"
# Per-agent rendered skills. `openfactory init`/`up` write each agent's skill
# here from the manifest; the backend injects it into every run workspace.
SKILLS_PATH = STATE_DIR / "skills"
DATA_PATH = STATE_DIR / "data"
