"""The project's tools: declared in the repository, installed once.

The checks image contains no language. A project names the tools and system packages
it needs in ``mise.toml``, and those only its tests need in ``mise.test.toml``
(see ``openfactory.paths`` for who owns which). This module turns the two
files into an image derived from the checks image, and the gate runs setup and
every check in it.

The image is named after the files' content. An unchanged list therefore
installs nothing, and a list that a run changed gets an image of its own: it
can never alter the tools of a run that uses another list. Only the two files
reach the installation, never the rest of the workspace, so the same name
always stands for the same input.
"""

from __future__ import annotations

import hashlib
import shutil
import tomllib
from pathlib import Path

from .paths import TOOL_FILES
from .sandbox import DockerSandbox

IMAGE = "openfactory-tools"
# Images kept for reuse, newest first; every one can take gigabytes.
_KEPT_IMAGES = 5


class ToolsError(RuntimeError):
    """The declared tools cannot be installed; the message is the output."""


def declared_tools(workspace: Path) -> dict[str, str]:
    """The project's own tools and their versions, without the tests' extras."""
    try:
        config = tomllib.loads((workspace / TOOL_FILES[0]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        # A missing or broken file is for the gate to report.
        return {}
    tools = config.get("tools")
    if not isinstance(tools, dict):
        return {}
    return {
        name: str(value.get("version", "")) if isinstance(value, dict) else str(value)
        for name, value in tools.items()
    }


async def tools_image(sandbox: DockerSandbox, workspace: Path, scratch: Path, run_id: str) -> str:
    """The image with the tools that ``workspace`` declares; installs them if new.

    ``scratch`` is an unused directory that Docker can mount.
    """
    base = sandbox.settings.checks_image
    files = [
        workspace / name
        for name in TOOL_FILES
        if (workspace / name).is_file() and not (workspace / name).is_symlink()
    ]
    if not files:
        return base
    # The base image counts by identity: a development tag is rebuilt in place.
    digest = hashlib.sha256((await sandbox.checks_image_id()).encode())
    scratch.mkdir()
    for file in files:
        shutil.copyfile(file, scratch / file.name)
        digest.update(b"\0" + file.name.encode() + b"\0" + file.read_bytes())
    image = f"{IMAGE}:{digest.hexdigest()[:16]}"
    if await sandbox.image_id(image) is None:
        result = await sandbox.derive_image(image, ["install-tools"], scratch, run_id=run_id)
        if result.returncode != 0:
            raise ToolsError((result.stdout + result.stderr).strip())
        await sandbox.keep_newest_images(IMAGE, _KEPT_IMAGES)
    return image
