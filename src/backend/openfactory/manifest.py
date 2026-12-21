"""Project state written by `openfactory up`.

Everything OpenFactory generates lives under the state directory: the
manifest, the `.env` file, the Compose stack, runtime data, and connector
plugin scaffolds. That keeps the host clean and makes a full reset a single
directory delete.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from .models import CheckSpec
from .paths import (  # noqa: F401 - re-exported for callers of this module
    COMPOSE_NAME,
    COMPOSE_PATH,
    DATA_PATH,
    ENV_NAME,
    ENV_PATH,
    MANIFEST_NAME,
    MANIFEST_PATH,
    PLUGINS_PATH,
    SKILLS_PATH,
    STATE_DIR,
    STATE_DIR_NAME,
)

MANIFEST_VERSION = "openfactory/v1"


class ProjectConfig(BaseModel):
    name: str = "openfactory"


class RuntimeConfig(BaseModel):
    env: str = "dev"
    api_port: int = 8000
    cockpit_port: int = 5173
    # The coding-agent runtime provider. OpenCode is the only one that runs
    # today; the field lets the cockpit switch providers later.
    agent_runtime: str = "opencode"


class ModelsConfig(BaseModel):
    connector: str = "opencode-zen"
    coder_alias: str = "factory/coder"
    planner_alias: str = "factory/planner"
    zen_base_url: str = "https://opencode.ai/inference/openai/v1"
    zen_coder_model: str = "claude-opus-5"
    # The planner interviews and drafts issues: a haiku/mini-class default is
    # effective there and keeps the plan workflow cheap.
    zen_planner_model: str = "claude-haiku-5-5"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_coder_model: str = "gpt-4.1"
    openai_planner_model: str = "gpt-4.1-mini"

    @field_validator("connector")
    @classmethod
    def _normalize_connector(cls, value: str) -> str:
        # The free-tier connector was removed: OpenCode serves free models only
        # to its own app. Legacy manifests are upgraded to the Console connector.
        return "opencode-zen" if value == "opencode-free" else value


class RepositoryConfig(BaseModel):
    connector: str = "github"
    default: str | None = None
    default_branch: str | None = None
    pr_review: bool = True


class AgentSandboxConfig(BaseModel):
    """The agent sandbox: minimal image, internal network, gateway-only reach."""

    image: str = "openfactory-agent:dev"
    network: str = "openfactory-agent"
    timeout: int = 3600


class ChecksSandboxConfig(BaseModel):
    """The checks (gate) sandbox: toolchain image, egress for dependency pulls."""

    image: str = "openfactory-gate:dev"
    network: str = "openfactory-gate"
    timeout: int = 3600


class SandboxConfig(BaseModel):
    agent: AgentSandboxConfig = Field(default_factory=AgentSandboxConfig)
    checks: ChecksSandboxConfig = Field(default_factory=ChecksSandboxConfig)
    uid: int = 1000
    gid: int = 1000
    virtual_keys: bool = True

    @model_validator(mode="before")
    @classmethod
    def _upgrade_flat_sandbox(cls, data: object) -> object:
        """Adopt manifests written before the agent/checks sandbox split.

        The pre-split `sandbox:` section carried one image/network/timeout used
        for both roles; the image and network were the agent's (it existed
        first), and the timeout becomes both roles' default.
        """
        if not isinstance(data, dict) or "image" not in data or "agent" in data:
            return data
        upgraded = dict(data)
        image = upgraded.pop("image", None)
        network = upgraded.pop("network", None)
        timeout = upgraded.pop("timeout", None)
        agent: dict = {}
        if image is not None:
            agent["image"] = image
        if network is not None:
            agent["network"] = network
        if timeout is not None:
            agent["timeout"] = timeout
        if agent:
            upgraded["agent"] = agent
        return upgraded


class ChecksConfig(BaseModel):
    """Static checks the gate container runs before committing and pushing.

    `checks` are named commands with a stage; the human's entries override
    auto-discovered ones by name. With nothing configured, no checks run.
    """

    auto: bool = False
    attempts: int = Field(default=3, ge=1)
    checks: list[CheckSpec] = Field(default_factory=list)


class AgentConfig(BaseModel):
    """Subsettings for one agent the factory runs.

    Per-agent skills live as files under `<state>/skills/<name>/SKILL.md`;
    the backend seeds the defaults and an operator's edit always wins. More
    per-agent knobs (model alias, prompts) will grow here as agents are added.
    """


class PluginsConfig(BaseModel):
    path: str = str(PLUGINS_PATH)


class Manifest(BaseModel):
    apiVersion: str = MANIFEST_VERSION
    project: ProjectConfig = Field(default_factory=ProjectConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    repository: RepositoryConfig = Field(default_factory=RepositoryConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    checks: ChecksConfig = Field(default_factory=ChecksConfig)
    # One subsetting per agent. Today: the implementer of the coding workflow
    # and the planner of the plan workflow — each entry keeps its own knobs.
    agents: dict[str, AgentConfig] = Field(
        default_factory=lambda: {
            "implementer": AgentConfig(),
            "planner": AgentConfig(),
        }
    )
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)

    @model_validator(mode="before")
    @classmethod
    def _upgrade_agent_names(cls, data: object) -> object:
        """Adopt manifests written before the builder→implementer rename, and
        add the planner to manifests written before the plan workflow."""
        if not isinstance(data, dict):
            return data
        agents = data.get("agents")
        if not isinstance(agents, dict):
            return data
        upgraded = dict(agents)
        if "builder" in upgraded:
            upgraded.setdefault("implementer", upgraded.pop("builder"))
        # A planner-less manifest still gets the planner's entry so the
        # cockpit lists it. Old manifests may carry a `skill` key per agent;
        # it is ignored (skills are files under the state dir now).
        if "planner" not in upgraded:
            upgraded["planner"] = {}
        return {**data, "agents": upgraded}


def load_manifest(path: Path | str = str(MANIFEST_PATH)) -> Manifest:
    file = Path(path)
    if not file.is_file():
        raise FileNotFoundError(
            f"{file} not found. Run `openfactory up` in your project directory first."
        )
    raw = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{file} is not a YAML mapping")
    version = raw.get("apiVersion")
    if version != MANIFEST_VERSION:
        raise ValueError(
            f"{file} has apiVersion {version!r}; expected {MANIFEST_VERSION!r}"
        )
    return Manifest.model_validate(raw)


def save_manifest(manifest: Manifest, path: Path | str = str(MANIFEST_PATH)) -> Path:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        yaml.dump(
            manifest.model_dump(mode="json"),
            sort_keys=False,
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return file
