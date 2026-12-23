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
    implementer_alias: str = "factory/implementer"
    planner_alias: str = "factory/planner"
    orchestrator_alias: str = "factory/orchestrator"
    tester_alias: str = "factory/tester"
    reviewer_alias: str = "factory/reviewer"
    zen_base_url: str = "https://opencode.ai/inference/openai/v1"
    zen_implementer_model: str = "claude-opus-5"
    # The planner interviews and drafts issues, and the orchestrator routes
    # and relays: haiku/mini-class defaults are effective there and keep
    # those workflows cheap.
    zen_planner_model: str = "claude-haiku-5-5"
    zen_orchestrator_model: str = "claude-haiku-5-5"
    # The tester and the reviewer write adversarial tests and judge changes —
    # judgment work, so they default to the implementer's model and stay
    # separately switchable per agent.
    zen_tester_model: str = "claude-opus-5"
    zen_reviewer_model: str = "claude-opus-5"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_implementer_model: str = "gpt-4.1"
    openai_planner_model: str = "gpt-4.1-mini"
    openai_orchestrator_model: str = "gpt-4.1-mini"
    openai_tester_model: str = "gpt-4.1"
    openai_reviewer_model: str = "gpt-4.1"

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

    Skills are factory-owned built-ins: the bundle injects the agent's
    complete skill and the cockpit displays it read-only, with no
    operator-writable artifact anywhere. More per-agent knobs will grow here
    as agents are added.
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
    # One subsetting per agent. The implementer of the coding workflow, the
    # planner of the plan workflow, and the implement workflow's three relay
    # agents — the orchestrator, the tester, and the reviewer — each keep
    # their own entry.
    agents: dict[str, AgentConfig] = Field(
        default_factory=lambda: {
            "implementer": AgentConfig(),
            "planner": AgentConfig(),
            "orchestrator": AgentConfig(),
            "tester": AgentConfig(),
            "reviewer": AgentConfig(),
        }
    )
    plugins: PluginsConfig = Field(default_factory=PluginsConfig)

    @model_validator(mode="before")
    @classmethod
    def _upgrade_agent_names(cls, data: object) -> object:
        """Adopt manifests written before the builder→implementer rename, and
        backfill agents added by later workflows."""
        if not isinstance(data, dict):
            return data
        agents = data.get("agents")
        if not isinstance(agents, dict):
            return data
        upgraded = dict(agents)
        if "builder" in upgraded:
            upgraded.setdefault("implementer", upgraded.pop("builder"))
        # A manifest written before an agent existed still gets its entry so
        # the cockpit lists it. Old manifests may carry a `skill` key per
        # agent; it is ignored (skills are factory-owned built-ins now).
        for name in ("planner", "orchestrator", "tester", "reviewer"):
            upgraded.setdefault(name, {})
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
