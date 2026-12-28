"""Environment-driven configuration.

`OPENFACTORY_*` variables map to snake_case fields. Compose sets absolute paths;
local development defaults to `.openfactory/` so generated state stays together.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .models import CheckSpec
from .paths import ENV_NAME, ENV_PATH, STATE_DIR

_OUR_SANDBOX_IMAGE = re.compile(
    r"^(ghcr\.io/marianditt/)?openfactory-(agent|gate|quality|sandbox):(dev$|v\d)"
)


def _shipped_fixture_repo() -> Path:
    """The template repository shipped with the source checkout.

    The package sits at a different depth in a source checkout
    (``src/backend/openfactory``), an installed wheel (``site-packages``),
    and a release image (``/app/openfactory``), so a hardcoded ancestor
    count would crash the import — and with it every request the backend
    could ever serve. Walk up from this module to the tree that carries
    ``fixtures/`` instead; an install that ships no fixtures (the release
    image) anchors to the filesystem root, and the test factory reports the
    missing directory when it is asked for one.
    """
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "fixtures" / "demo-repo"
        if candidate.is_dir():
            return candidate
    return here.parents[-1] / "fixtures" / "demo-repo"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPENFACTORY_",
        # The canonical generated config is the state directory's `.env`,
        # anchored to the project root — one file, no cwd-dependent
        # fallbacks. The backend container mounts the same file at /state
        # so cockpit-driven setup can write secrets back to it. Missing
        # files are ignored by pydantic.
        env_file=(
            str(ENV_PATH),
            "/state/.env",
        ),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "dev"

    # Generated state root. Compose mounts `.openfactory/` at /state so the
    # backend can persist cockpit-entered secrets into the canonical .env.
    state_dir: Path = Field(
        default=STATE_DIR,
        validation_alias=AliasChoices("OPENFACTORY_STATE_DIR", "state_dir"),
    )

    # Persistence. `None` means "anchor under the resolved state root" —
    # see `_anchor_generated_paths`: a static default here would stay tied to
    # the working directory this process happened to start in, so setting
    # OPENFACTORY_STATE_DIR alone would move the .env but not the database.
    db_path: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENFACTORY_DB_PATH", "OPENFACTORY_DB", "db_path"),
    )
    checkpoints_path: Path | None = None

    # Workspaces
    workspaces_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPENFACTORY_WORKSPACES_DIR", "OPENFACTORY_WORKSPACES", "workspaces_dir"
        ),
    )
    # Host-side path that mirrors workspaces_dir. Needed when the backend runs in
    # a container but spawns sandbox containers via the Docker socket.
    host_workspaces_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPENFACTORY_HOST_WORKSPACES_DIR",
            "OPENFACTORY_HOST_WORKSPACES",
            "host_workspaces_dir",
        ),
    )
    # Host-side path that mirrors agents_dir, for the same containerized setup.
    host_agents_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPENFACTORY_HOST_AGENTS_DIR",
            "OPENFACTORY_HOST_SESSIONS",
            "host_agents_dir",
        ),
    )
    # Git metadata for run checkouts lives OUTSIDE the workspace that is mounted
    # into the sandbox: the agent edits files but can never reach .git (config,
    # hooks, refs). The backend addresses it with explicit --git-dir/--work-tree.
    git_dirs_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENFACTORY_GIT_DIRS_DIR", "git_dirs_dir"),
    )
    # The agents' conversations and working copies, one directory per run.
    agents_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPENFACTORY_AGENTS_DIR", "OPENFACTORY_SESSIONS_DIR", "agents_dir"
        ),
    )
    # Mirrors for gate copies and upstream clones.
    mirrors_dir: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENFACTORY_MIRRORS_DIR", "OPENFACTORY_MIRRORS", "mirrors_dir"),
    )
    # Local connector plugins (scaffolded by `openfactory add connector`).
    plugin_path: Path | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENFACTORY_PLUGIN_PATH", "plugin_path"),
    )
    # Test factory only. Production code never reads this flag; test agents and
    # providers refuse to construct unless it is enabled explicitly.
    testing: bool = False
    # The local template repository the fixture provider copies from. Anchored
    # by walking up to the tree that ships it (see `_shipped_fixture_repo`),
    # never by counting this module's ancestors.
    fixture_repo: Path = Field(default_factory=_shipped_fixture_repo)

    # Repository connectors
    repo_connector: str = "github"
    repo_default: str | None = None
    repo_default_branch: str | None = None
    # Issue tracker connectors: where the plan workflow files its issues.
    # GitHub is the only built-in tracker; plugins can register Jira/Azure
    # style connectors under their own name and select them here.
    issue_tracker: str = "github"
    # Named checks for multi-language repos (lint, format, typecheck, tests…).
    # Per-repository saved checks (the cockpit) take precedence; with none
    # saved, these entries are the whole gate.
    checks: list[CheckSpec] = Field(default_factory=list)
    # Bound on automatic retry attempts before the human is asked to continue
    # or cancel. Every automatic loop-back counts: a failed checks gate, a
    # failed tests gate, an implementation reviewer rejection, or a rebase that stops with
    # conflicts N times. The same bound also limits the relay itself — more
    # than N calls to either delegate (the tester, the implementer) without
    # a commit escalates. A clarifying question never counts and never
    # escalates. The default of 5 lets the factory retry four times, then
    # asks on the fifth attempt; each human Continue resets the count.
    attempts: int = Field(default=5, ge=1)
    # Pre-commit safety limits. The gate runs on a throwaway workspace copy,
    # so these catch what the implementing agent itself leaves behind: a
    # commit that would sweep an unreasonable number of files or an
    # unreasonable amount of data is rejected loudly (the error lists the
    # offending paths) instead of polluting the branch. Zero disables a
    # limit.
    commit_max_files: int = Field(
        default=500,
        validation_alias=AliasChoices(
            "OPENFACTORY_COMMIT_MAX_FILES", "commit_max_files"
        ),
    )
    commit_max_file_bytes: int = Field(
        default=5 * 1024 * 1024,
        validation_alias=AliasChoices(
            "OPENFACTORY_COMMIT_MAX_FILE_BYTES", "commit_max_file_bytes"
        ),
    )
    commit_max_total_bytes: int = Field(
        default=25 * 1024 * 1024,
        validation_alias=AliasChoices(
            "OPENFACTORY_COMMIT_MAX_TOTAL_BYTES", "commit_max_total_bytes"
        ),
    )
    github_token: str | None = Field(
        default=None,
        validation_alias=AliasChoices("OPENFACTORY_GITHUB_TOKEN", "GITHUB_TOKEN"),
    )
    github_api_url: str = "https://api.github.com"
    github_git_url: str = "https://github.com"
    github_merge_method: str = "squash"
    pr_review: bool = True

    @model_validator(mode="after")
    def _anchor_generated_paths(self) -> Settings:
        """Anchor every unset generated path under the resolved state root.

        ``OPENFACTORY_STATE_DIR`` moves the whole factory: the database,
        workspaces, git dirs, mirrors, sessions, and plugins follow the state
        root unless a finer-grained variable pins one of them. Static
        defaults cannot express that — they would stay anchored to the
        working directory this process happened to start in, and the state
        root would only ever move the ``.env`` file.
        """
        data = self.state_dir / "data"
        if self.db_path is None:
            self.db_path = data / "openfactory.db"
        if self.workspaces_dir is None:
            self.workspaces_dir = data / "workspaces"
        if self.git_dirs_dir is None:
            self.git_dirs_dir = data / "gitdirs"
        if self.mirrors_dir is None:
            self.mirrors_dir = data / "mirrors"
        if self.agents_dir is None:
            self.agents_dir = data / "agents"
        if self.plugin_path is None:
            self.plugin_path = self.state_dir / "openfactory_plugins"
        return self

    @model_validator(mode="after")
    def _follow_the_release(self) -> Settings:
        """Run the sandbox images of this very release.

        Earlier versions wrote their own image names into `.env`, where they
        outlived every upgrade: a new backend kept using the sandbox of the
        first install. Such an entry is not a choice, so it does not count.
        """
        for role, field in (
            ("agent", "agent_image"),
            ("gate", "checks_image"),
            ("quality", "quality_image"),
        ):
            chosen = getattr(self, field)
            if chosen is None or _OUR_SANDBOX_IMAGE.match(chosen):
                release = (self.self_image or "").replace("-backend:", f"-{role}:")
                setattr(self, field, release or f"openfactory-{role}:dev")
        return self

    @field_validator("repo_connector")
    @classmethod
    def _normalize_repo_connector(cls, value: str) -> str:
        # Older manifests/configs used ``auto`` to mean "fixture when no repo is
        # set". Production now always requires a real provider.
        return "github" if value == "auto" else value

    # Sandboxes — one profile per role.
    #
    # The agent sandbox runs one coding-agent harness and nothing else, on an
    # internal network whose only way out is the backend's egress proxy. The checks (gate) sandbox runs
    # repo toolchains and e2e suites: a full toolchain image on an
    # egress-enabled network (dependency installs, Docker-in-docker pulls).
    # The images follow the backend's own release; set one only to replace it.
    agent_image: str | None = None
    agent_network: str = Field(
        default="openfactory-agent",
        validation_alias=AliasChoices(
            "OPENFACTORY_AGENT_NETWORK", "OPENFACTORY_SANDBOX_NETWORK", "agent_network"
        ),
    )
    agent_timeout: int = Field(
        default=3600,
        validation_alias=AliasChoices(
            "OPENFACTORY_AGENT_TIMEOUT", "OPENFACTORY_SANDBOX_TIMEOUT", "agent_timeout"
        ),
    )
    checks_image: str | None = None
    # The quality gate's analyzers; follows the release like the images above.
    quality_image: str | None = None
    # The image this backend runs from, set by the release's Compose file.
    self_image: str | None = None
    checks_network: str = Field(
        default="openfactory-gate",
        validation_alias=AliasChoices("OPENFACTORY_CHECKS_NETWORK", "checks_network"),
    )
    checks_timeout: int = Field(
        default=3600,
        validation_alias=AliasChoices("OPENFACTORY_CHECKS_TIMEOUT", "checks_timeout"),
    )
    # Docker-in-docker for e2e checks: a privileged `docker:dind` sidecar per
    # gate round, reachable only from the gate network. Disable on hosts that
    # cannot run privileged containers; docker-dependent checks then fail
    # loudly instead of silently passing.
    checks_dind: bool = Field(
        default=True,
        validation_alias=AliasChoices("OPENFACTORY_CHECKS_DIND", "checks_dind"),
    )
    checks_dind_image: str = Field(
        default="docker:dind",
        validation_alias=AliasChoices("OPENFACTORY_CHECKS_DIND_IMAGE", "checks_dind_image"),
    )
    # The OpenFactory checkout, for a backend that runs from one. Used to
    # rebuild local sandbox images when they were pruned (e.g. by
    # `openfactory reset`) while the backend stayed up.
    project_dir: Path = Field(
        default_factory=Path.cwd,
        validation_alias=AliasChoices("OPENFACTORY_PROJECT_DIR", "project_dir"),
    )
    # Optional explicit build contexts; when unset, the per-role Dockerfiles
    # are discovered under the project directory (including a checkout kept as
    # a subdirectory of the factory directory). The legacy single
    # sandbox_build_context key maps onto the agent context.
    agent_build_context: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPENFACTORY_AGENT_BUILD_CONTEXT", "OPENFACTORY_SANDBOX_BUILD_CONTEXT",
            "agent_build_context",
        ),
    )
    checks_build_context: Path | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "OPENFACTORY_CHECKS_BUILD_CONTEXT", "checks_build_context"
        ),
    )
    # Where the agent sandbox reaches the backend's egress proxy. Compose sets
    # it; unset, the backend runs on the host and the network's own gateway
    # address leads there.
    agent_proxy_url: str | None = None
    # The storage volumes of the AI accounts are named after this.
    account_volume: str = "openfactory-account"
    sandbox_uid: int = 1000
    sandbox_gid: int = 1000

    agent_rate_limit_retries: int = 2
    agent_rate_limit_backoff: int = 60
    # How long a model is skipped when its provider does not say when it is
    # available again.
    agent_limit_cooldown: int = 1800
    # How often a run being executed checks for a cancellation request while it
    # is inside a node. Nodes check on entry, not mid-execution; without this
    # poll a run stuck in one long node (an agent in an endless loop, a hung
    # gate) could never be stopped.
    cancel_poll_seconds: float = 2.0

    @property
    def checkpoints_db(self) -> Path:
        return self.checkpoints_path or self.db_path.with_name("checkpoints.db")

    @property
    def env_file_path(self) -> Path:
        """The canonical generated `.env` file for this factory."""
        return self.state_dir / ENV_NAME

    def ensure_dirs(self) -> None:
        for path in (
            self.state_dir,
            self.db_path.parent,
            self.workspaces_dir,
            self.git_dirs_dir,
            self.agents_dir,
            self.mirrors_dir,
            self.checkpoints_db.parent,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def host_path_for(self, local: Path) -> Path:
        """Map a path the backend sees to the host path Docker must mount."""
        resolved = local.resolve()
        for base, host in (
            (self.workspaces_dir, self.host_workspaces_dir),
            (self.agents_dir, self.host_agents_dir),
        ):
            if host is not None and resolved.is_relative_to(base.resolve()):
                return (host / resolved.relative_to(base.resolve())).resolve()
        return resolved


def get_settings() -> Settings:
    """Return a fresh settings snapshot; nothing is cached process-wide."""
    return Settings()


async def settings_for(request: Any) -> Settings:
    """The live settings snapshot for one request.

    The app owns an explicit settings loader; tests and minimal apps that only
    set ``app.state.settings`` fall back to that snapshot.
    """
    loader = getattr(request.app.state, "settings_loader", None)
    if loader is not None:
        return await loader()
    return request.app.state.settings
