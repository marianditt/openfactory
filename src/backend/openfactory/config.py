"""Environment-driven configuration.

`OPENFACTORY_*` variables map to snake_case fields. Compose sets absolute paths;
local development defaults to `.openfactory/` so generated state stays together.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .models import CheckSpec
from .paths import ENV_NAME, ENV_PATH, STATE_DIR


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

    # Agent runtime provider: the coding-agent platform the factory drives.
    # OpenCode is the only available runtime today; the field exists so setup
    # can model (and later switch to) another provider without a schema change.
    agent_runtime: str = "opencode"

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
    # Persistent OpenCode sessions, one directory per (run, agent). Only the
    # `session` subdirectory is ever mounted into a sandbox container;
    # `meta.json` beside it (with the per-instance gateway key) stays
    # backend-private.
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
    # failed tests gate, a reviewer rejection, or a rebase that stops with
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

    @field_validator("repo_connector")
    @classmethod
    def _normalize_repo_connector(cls, value: str) -> str:
        # Older manifests/configs used ``auto`` to mean "fixture when no repo is
        # set". Production now always requires a real provider.
        return "github" if value == "auto" else value

    @field_validator("model_connector")
    @classmethod
    def _normalize_model_connector(cls, value: str) -> str:
        # OpenCode serves its free-tier models only to its own app, so the
        # ``opencode-free`` connector never worked through the gateway and was
        # removed. Legacy manifests are upgraded to the Console connector,
        # which requires an API key.
        return "opencode-zen" if value == "opencode-free" else value

    # Agent and model aliases. Every agent rides `factory/<its own name>`,
    # so the roster, the gateway aliases, and the graph's agent nodes are one
    # vocabulary. The planner — the interview-and-file-issues agent of the
    # plan workflow — and the orchestrator — the implement workflow's
    # routing-and-relaying entry point — default to cheap-but-effective
    # haiku/mini-class models; the tester and the reviewer do judgment work
    # and default to the implementer's model. Each is switchable per agent
    # at runtime.
    implementer_model: str = "factory/implementer"
    planner_model: str = "factory/planner"
    orchestrator_model: str = "factory/orchestrator"
    tester_model: str = "factory/tester"
    reviewer_model: str = "factory/reviewer"

    # Models / connectors
    model_connector: str = "opencode-zen"
    # Console pay-as-you-go serves OpenAI chat completions under /openai/v1;
    # the backend's proxy appends /chat/completions to this base.
    zen_base_url: str = "https://opencode.ai/inference/openai/v1"
    zen_implementer_model: str = "claude-opus-5"
    # The planner interviews and drafts issues, and the orchestrator routes
    # and relays: haiku/mini-class models are effective there and keep both
    # workflows cheap. The operator can switch them per agent (see
    # `store.set_agent_model`) like the implementer's.
    zen_planner_model: str = "claude-haiku-5-5"
    zen_orchestrator_model: str = "claude-haiku-5-5"
    # The tester and the reviewer write adversarial tests and review changes
    # — judgment work, so they default to the implementer's model and stay
    # separately switchable per agent.
    zen_tester_model: str = "claude-opus-5"
    zen_reviewer_model: str = "claude-opus-5"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_implementer_model: str = "gpt-4.1"
    openai_planner_model: str = "gpt-4.1-mini"
    openai_orchestrator_model: str = "gpt-4.1-mini"
    openai_tester_model: str = "gpt-4.1"
    openai_reviewer_model: str = "gpt-4.1"

    # Sandboxes — one profile per role.
    #
    # The agent sandbox runs headless OpenCode and nothing else: a minimal
    # image (opencode + ripgrep) on an internal network whose only other
    # member is the backend's gateway proxy. The checks (gate) sandbox runs
    # repo toolchains and e2e suites: a full toolchain image on an
    # egress-enabled network (dependency installs, Docker-in-docker pulls).
    # Legacy OPENFACTORY_SANDBOX_* keys map onto the agent profile.
    agent_image: str = Field(
        default="openfactory-agent:dev",
        validation_alias=AliasChoices(
            "OPENFACTORY_AGENT_IMAGE", "OPENFACTORY_SANDBOX_IMAGE", "agent_image"
        ),
    )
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
    checks_image: str = Field(
        default="openfactory-gate:dev",
        validation_alias=AliasChoices("OPENFACTORY_CHECKS_IMAGE", "checks_image"),
    )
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
    # Host path of the OpenFactory checkout, mounted read-only into the backend
    # container by Compose. Used to rebuild local sandbox images when they were
    # pruned (e.g. by `openfactory reset`) while the stack stayed up.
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
    # Where the agent sandbox reaches the backend's model-gateway proxy. Compose
    # overrides this with the container-network URL; the default serves a
    # backend running on the host (the sandbox's docker run adds the
    # host-gateway entry).
    agent_gateway_base_url: str = Field(
        default="http://host.docker.internal:8000/gateway/v1",
        validation_alias=AliasChoices(
            "OPENFACTORY_AGENT_GATEWAY_BASE_URL",
            # Older installs pinned these names; the LiteLLM one predates the
            # in-process gateway proxy.
            "OPENFACTORY_SANDBOX_GATEWAY_BASE_URL",
            "OPENFACTORY_SANDBOX_LITELLM_BASE_URL",
            "agent_gateway_base_url",
        ),
    )
    sandbox_uid: int = 1000
    sandbox_gid: int = 1000

    # Model credentials. `OPENCODE_API_KEY` keeps its conventional name (no
    # prefix) so the CLI can share it with the rest of the stack. The backend's
    # gateway proxy holds these server-side; sandboxes only ever hold a
    # per-run token.
    opencode_api_key: str | None = Field(default=None, validation_alias="OPENCODE_API_KEY")
    openai_api_key: str | None = None
    # How long the proxy waits on the upstream model provider per request.
    gateway_timeout: int = 600
    # Issue short-lived per-run gateway tokens instead of one shared token.
    sandbox_virtual_keys: bool = True
    sandbox_virtual_key_ttl: str = "2h"

    # Persistent agent sessions. One OpenCode session per (run, agent): each
    # send starts a fresh sandbox container that mounts that agent's session
    # directory and continues the same conversation, so restarts, interrupts,
    # and idle waits are harmless. The per-instance token is revoked when the
    # agent's instance closes.
    agent_key_ttl: str = "24h"
    agent_rate_limit_retries: int = 2
    agent_rate_limit_backoff: int = 60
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

    @property
    def uses_opencode_connector(self) -> bool:
        return self.model_connector in {"opencode-zen", "opencode-go"}

    @property
    def implementer_model_id(self) -> str:
        """The concrete model id the agent will run, not the gateway alias."""
        if self.uses_opencode_connector:
            return self.zen_implementer_model
        return self.openai_implementer_model

    @property
    def planner_model_id(self) -> str:
        """The concrete model id behind the planner's `factory/planner` alias."""
        if self.uses_opencode_connector:
            return self.zen_planner_model
        return self.openai_planner_model

    @property
    def orchestrator_model_id(self) -> str:
        """The concrete model id behind the orchestrator's `factory/orchestrator` alias."""
        if self.uses_opencode_connector:
            return self.zen_orchestrator_model
        return self.openai_orchestrator_model

    @property
    def tester_model_id(self) -> str:
        """The concrete model id behind the tester's `factory/tester` alias."""
        if self.uses_opencode_connector:
            return self.zen_tester_model
        return self.openai_tester_model

    @property
    def reviewer_model_id(self) -> str:
        """The concrete model id behind the reviewer's `factory/reviewer` alias."""
        if self.uses_opencode_connector:
            return self.zen_reviewer_model
        return self.openai_reviewer_model

    def model_alias_for(self, agent: str) -> str:
        """The OpenCode model alias one factory agent's definition rides.

        ``factory/<alias>`` names the gateway provider's per-agent entry, so
        a definition never hardcodes a concrete upstream model: switching an
        agent's model rewrites the binding, not the agent files.
        """
        aliases = {
            "implementer": self.implementer_model,
            "planner": self.planner_model,
            "orchestrator": self.orchestrator_model,
            "tester": self.tester_model,
            "reviewer": self.reviewer_model,
        }
        try:
            return aliases[agent]
        except KeyError:
            raise ValueError(
                f"unknown factory agent {agent!r} (choose from {sorted(aliases)})"
            ) from None

    def model_id_for(self, agent: str) -> str:
        """The connector-default concrete model behind one agent's alias.

        The operator's per-agent database choice (`store.set_agent_model`)
        wins over this at run time; this is the preset the cockpit falls
        back to and displays as each agent's default.
        """
        ids = {
            "implementer": self.implementer_model_id,
            "planner": self.planner_model_id,
            "orchestrator": self.orchestrator_model_id,
            "tester": self.tester_model_id,
            "reviewer": self.reviewer_model_id,
        }
        try:
            return ids[agent]
        except KeyError:
            raise ValueError(
                f"unknown factory agent {agent!r} (choose from {sorted(ids)})"
            ) from None

    def host_workspace_for(self, local_workspace: Path) -> Path:
        """Map a container-side workspace path to the host path Docker must mount."""
        if self.host_workspaces_dir is None:
            return local_workspace.resolve()
        try:
            rel = local_workspace.resolve().relative_to(self.workspaces_dir.resolve())
        except ValueError:
            return local_workspace.resolve()
        return (self.host_workspaces_dir / rel).resolve()

    def host_agent_dir_for(self, local_agent_dir: Path) -> Path:
        """Map a container-side session-directory path to the host mount path."""
        if self.host_agents_dir is None:
            return local_agent_dir.resolve()
        try:
            rel = local_agent_dir.resolve().relative_to(self.agents_dir.resolve())
        except ValueError:
            return local_agent_dir.resolve()
        return (self.host_agents_dir / rel).resolve()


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
