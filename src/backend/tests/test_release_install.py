"""The backend must import from a release image's install layout.

The release image (``src/backend/Dockerfile``) copies the package to
``/app/openfactory`` and runs uvicorn from ``/app`` — uvicorn puts the app
directory first on ``sys.path``, so the *copied* package shadows the
pip-installed one and every import-time default is evaluated with the module
at ``/app/openfactory/<file>``, two levels below the filesystem root. A
source checkout keeps the package at ``src/backend/openfactory`` — four
levels deep. Import-time defaults must not assume either depth.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PACKAGE = BACKEND_ROOT / "openfactory"
CONFIG_SOURCE = (PACKAGE / "config.py").read_text(encoding="utf-8")

# The release image's module path: the exact depth uvicorn imports from.
RELEASE_CONFIG_PATH = "/app/openfactory/config.py"


def test_settings_builds_at_the_release_install_depth() -> None:
    """``class Settings`` must define itself at any package depth.

    The class body evaluates its field defaults at import time; a default
    that indexes a hardcoded ancestor count of the source checkout crashes
    the release backend before a single request is served (the backend
    container then restart-loops and the cockpit shows no version and no
    connector settings).
    """
    namespace: dict[str, object] = {
        "__file__": RELEASE_CONFIG_PATH,
        "__name__": "openfactory.config",
        # Relative imports inside the exec'd module resolve against the
        # real package, exactly like an import through the loader would.
        "__package__": "openfactory",
    }
    exec(compile(CONFIG_SOURCE, RELEASE_CONFIG_PATH, "exec"), namespace)  # noqa: S102

    settings = namespace["Settings"](_env_file=None)  # type: ignore[call-arg]

    # The fixture template stays addressable — anchored by walking up, not
    # by counting ancestors — and never points into another package's tree.
    assert settings.fixture_repo.name == "demo-repo"
    assert "site-packages" not in str(settings.fixture_repo)


def test_the_package_imports_from_a_bare_install_root(tmp_path: Path) -> None:
    """The image layout (package plus pyproject at an arbitrary root) imports.

    Copies the package the way the Dockerfile does — nothing else ships in
    the image — and imports the whole app from there, with the install root
    as both the working directory and the first ``sys.path`` entry, the way
    uvicorn runs it.
    """
    root = tmp_path / "app"
    shutil.copytree(
        PACKAGE, root / "openfactory", ignore=shutil.ignore_patterns("__pycache__")
    )
    shutil.copy(BACKEND_ROOT / "pyproject.toml", root / "pyproject.toml")
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("OPENFACTORY_")},
        "PYTHONPATH": str(root),
        "OPENFACTORY_STATE_DIR": str(tmp_path / "state"),
    }
    probe = (
        "import importlib;"
        " m = importlib.import_module('openfactory.api.app');"
        " from openfactory.config import Settings;"
        " s = Settings();"
        " print(m.create_app().title, s.state_dir)"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.splitlines()[-1].startswith("OpenFactory")
