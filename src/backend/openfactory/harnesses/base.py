"""What the factory needs from a coding-agent harness.

A harness is the program that runs one agent round inside the sandbox. The
factory owns everything that decides how agents work — roles, skills, views,
access rules, and the result format — and hands an adapter neutral values. An
adapter only translates them into its program's files, arguments, and output
format, so it holds no rule of its own.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, ClassVar, Protocol

if TYPE_CHECKING:
    from ..config import Settings

# Where a round's container finds its files. `/workspace` is the role's view,
# `/factory` holds the adapter's configuration read-only, and `/account` is the
# account's private storage: the login and whatever the program keeps beside it.
WORKSPACE = "/workspace"
FACTORY = "/factory"
ACCOUNT = "/account"

# Where the factory's tools leave what the agent hands in. Only they write here:
# the agent's own file tools end at the workspace.
OUT = "/out"

# The factory's own tools: every harness starts the same program, whose file
# beside the adapter's configuration says what the role's tools are.
BULK_TOOL = "bulk_files"
LAYOUT_TOOL = "set_test_globs"
TOOLS_FILE = "tools.json"
TOOLS_COMMAND = ("factory-tools", f"{FACTORY}/{TOOLS_FILE}")


@dataclass(frozen=True)
class Access:
    """What one role may do in its view, beyond reading and searching it."""

    # May it change the files of its view?
    writes: bool
    # Globs it must not create a file at: something it cannot see may be there.
    hidden: tuple[str, ...]
    # The one dossier file every role writes, relative to the workspace.
    memory: str
    # The names of the factory's tools it has.
    tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class Limit:
    """The account refused more work for now; `resets_at` when it says so."""

    resets_at: datetime | None = None


@dataclass(frozen=True)
class Usage:
    """How much of one allowance window is used, from 0 to 1."""

    window: str
    used: float
    resets_at: datetime | None


@dataclass(frozen=True)
class ToolUse:
    """One tool call of an agent; its result comes back under the same id."""

    id: str
    name: str
    input: dict


@dataclass(frozen=True)
class ToolResult:
    """What a tool answered."""

    id: str
    text: str
    failed: bool = False


@dataclass(frozen=True)
class Event:
    """One line of a harness's output, reduced to what the factory acts on."""

    text: str = ""
    # Activity to show; never part of the agent's answer.
    thinking: str = ""
    tools: tuple[ToolUse, ...] = ()
    results: tuple[ToolResult, ...] = ()
    error: str = ""
    limit: Limit | None = None
    # The login is missing, expired, or revoked.
    signed_out: bool = False
    usage: tuple[Usage, ...] = ()
    # The conversation this line belongs to.
    session: str = ""


@dataclass(frozen=True)
class Model:
    """One model the account offers, with a warning the user should see."""

    id: str
    note: str = ""


class Harness(Protocol):
    """One adapter. Commands are argument lists for the harness's image."""

    name: ClassVar[str]
    # What the user connects, in the user's words.
    label: ClassVar[str]
    description: ClassVar[str]
    # The only hosts its container may reach.
    hosts: ClassVar[frozenset[str]]
    # Names it would obey if a repository carried them, at any depth.
    repo_files: ClassVar[frozenset[str]]
    environment: ClassVar[dict[str, str]]
    # The directory below ACCOUNT that holds conversations alone, so they can
    # live with their run. None when it stores them together with the login.
    session_dir: ClassVar[str | None]
    # A Dockerfile to build the image from on this machine, for a program its
    # vendor does not let others redistribute.
    dockerfile: ClassVar[str | None]
    # The ways to sign in, by the name the user chooses from.
    login_methods: ClassVar[dict[str, list[str]]]
    logout_command: ClassVar[list[str]]
    status_command: ClassVar[list[str]]

    def image(self, settings: Settings) -> str: ...

    def files(self, access: Access) -> dict[str, str]:
        """The configuration files of one round, by name below FACTORY."""

    def tool_name(self, tool: str) -> str:
        """What the program calls one of the factory's tools."""

    def command(self, *, model: str, session: str, prompt: str) -> list[str]:
        """Run one round in a conversation, or in a new one when ``session`` is empty.

        The program names a new conversation itself, and its output says how:
        OpenCode's gateway refuses its free models to a name it did not make.
        """

    def forget_command(self, session: str) -> list[str] | None:
        """Delete one conversation stored together with the login."""

    def read(self, line: str) -> Event:
        """Interpret one line of output; an uninteresting line is empty."""

    def signed_in(self, returncode: int, output: str) -> bool:
        """Interpret the output of ``status_command``."""

    def models_command(self) -> list[str] | None:
        """List the account's models, or None when `models` needs no output."""

    def models(self, output: str) -> list[Model]: ...


def expand_braces(pattern: str) -> list[str]:
    """Expand ``{a,b}`` into one glob per variant.

    The layout manifest's globs accept alternations, the harnesses' permission
    globs do not, and a pattern a matcher misreads would silently deny nothing.
    """
    start = pattern.find("{")
    group = _brace_group(pattern, start) if start != -1 else None
    if group is None:
        return [pattern]
    choices, end = group
    head, tail = pattern[:start], pattern[end + 1 :]
    return [variant for choice in choices for variant in expand_braces(f"{head}{choice}{tail}")]


def _brace_group(pattern: str, start: int) -> tuple[list[str], int] | None:
    """The choices of the group opening at ``start`` and where it closes."""
    depth, begin, choices = 0, start + 1, []
    for index in range(start, len(pattern)):
        char = pattern[index]
        if char == "{":
            depth += 1
        elif char == "," and depth == 1:
            choices.append(pattern[begin:index])
            begin = index + 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                choices.append(pattern[begin:index])
                return choices, index
    return None


def json_object(line: str) -> dict:
    """The JSON object on a line of output; empty when there is none."""
    try:
        payload = json.loads(line)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}
