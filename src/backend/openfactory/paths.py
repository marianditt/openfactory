"""Canonical locations for files OpenFactory generates inside a project.

Keeping every generated artifact under ``.openfactory/`` means a project can
be reset by deleting one directory, and the whole directory can be gitignored.

The state directory is anchored to the project root, not the working
directory: every invocation from anywhere inside a checkout — the repo root,
``src/backend``, a plugin scaffold — shares one ``.openfactory``. Deployments
that run from a plain working directory (a container with no project markers)
keep today's behavior: the state directory is the working directory's own.
"""

from __future__ import annotations

from pathlib import Path

STATE_DIR_NAME = ".openfactory"
# Markers that identify a project root when walking up from the working
# directory. The first directory carrying one wins; a working directory with
# none is its own root.
_ROOT_MARKERS = (".git", "pyproject.toml", "go.mod", "openfactory.yaml")


def project_root() -> Path:
    """The root of the project being operated on, starting from the cwd."""
    current = Path.cwd().resolve()
    for candidate in (current, *current.parents):
        if any((candidate / marker).exists() for marker in _ROOT_MARKERS):
            return candidate
    return current


STATE_DIR = project_root() / STATE_DIR_NAME
# Everything a run and its agents tell each other, inside the run's workspace.
DOSSIER_DIR = ".openfactory/run"
MANIFEST_NAME = "openfactory.yaml"
# Where a repository declares the tools and system packages it needs. The
# first file is the implementer's; the second, for what only the tests need,
# is the tester's.
SOURCE_TOOLS = "mise.toml"
TEST_TOOLS = "mise.test.toml"
TOOL_FILES = (SOURCE_TOOLS, TEST_TOOLS)
MANIFEST_PATH = STATE_DIR / MANIFEST_NAME
ENV_NAME = ".env"
ENV_PATH = STATE_DIR / ENV_NAME
COMPOSE_NAME = "compose.yaml"
COMPOSE_PATH = STATE_DIR / COMPOSE_NAME
PLUGINS_PATH = STATE_DIR / "openfactory_plugins"
DATA_PATH = STATE_DIR / "data"
