"""The coding-agent harnesses the factory can run, one adapter per module."""

from __future__ import annotations

from .base import Harness
from .claude_code import ClaudeCode
from .opencode import OpenCode

HARNESSES: dict[str, Harness] = {harness.name: harness for harness in (OpenCode(), ClaudeCode())}

# Files that would steer a harness if a repository carried them. No view ever
# contains one, whichever harness runs the round, so every model works from the
# same input.
REPO_FILES = frozenset().union(*(harness.repo_files for harness in HARNESSES.values()))
