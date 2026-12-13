"""Project state written by `openfactory up`.

Everything OpenFactory generates lives under `.openfactory/`: the manifest, the
`.env` file, the copied Compose stack, the rendered gateway config, runtime data,
and connector plugin scaffolds. That keeps the host project clean and makes a
full reset a single directory delete.
"""

from __future__ import annotations

import json
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

from .config import Settings
from .models import CheckSpec
from .opencode.bundle import DEFAULT_IMPLEMENTER_SKILL, DEFAULT_PLANNER_SKILL
from .paths import (  # noqa: F401 - re-exported for callers of this module
    COMPOSE_NAME,
    COMPOSE_PATH,
    DATA_PATH,
    ENV_NAME,
    ENV_PATH,
    GATEWAY_PATH,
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


class SandboxConfig(BaseModel):
    image: str = "openfactory-sandbox:dev"
    network: str = "openfactory-sandbox"
    timeout: int = 1800
    uid: int = 1000
    gid: int = 1000
    virtual_keys: bool = True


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

    The skill is the markdown injected into every workspace for this agent
    (`.opencode/skills/openfactory/SKILL.md`, one directory per agent name).
    `openfactory up` renders it to `.openfactory/skills/<name>/SKILL.md`,
    which the backend reads at bundle-writing time. More per-agent knobs
    (model alias, prompts) will grow here as agents are added.
    """

    skill: str = DEFAULT_IMPLEMENTER_SKILL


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
    # and the planner of the plan workflow — each entry keeps its own skill
    # and knobs.
    agents: dict[str, AgentConfig] = Field(
        default_factory=lambda: {
            "implementer": AgentConfig(),
            "planner": AgentConfig(skill=DEFAULT_PLANNER_SKILL),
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
        # A planner-less manifest still gets the planner's default entry so
        # `up` renders its skill and the cockpit lists it.
        if "planner" not in upgraded:
            upgraded["planner"] = {"skill": DEFAULT_PLANNER_SKILL}
        return {**data, "agents": upgraded}

    def settings(self) -> Settings:
        """Build settings from the manifest (without reading the current env file)."""
        models = self.models
        sandbox = self.sandbox
        checks = self.checks
        return Settings(
            env=self.runtime.env,
            agent_runtime=self.runtime.agent_runtime,
            coder_model=models.coder_alias,
            planner_model=models.planner_alias,
            model_connector=models.connector,
            zen_base_url=models.zen_base_url,
            zen_coder_model=models.zen_coder_model,
            zen_planner_model=models.zen_planner_model,
            openai_base_url=models.openai_base_url,
            openai_coder_model=models.openai_coder_model,
            openai_planner_model=models.openai_planner_model,
            repo_connector=self.repository.connector,
            repo_default=self.repository.default,
            repo_default_branch=self.repository.default_branch,
            pr_review=self.repository.pr_review,
            sandbox_image=sandbox.image,
            sandbox_network=sandbox.network,
            sandbox_timeout=sandbox.timeout,
            sandbox_uid=sandbox.uid,
            sandbox_gid=sandbox.gid,
            sandbox_virtual_keys=sandbox.virtual_keys,
            checks_auto=checks.auto,
            checks_attempts=checks.attempts,
            checks=list(checks.checks),
            plugin_path=Path(self.plugins.path),
        )

    def env_lines(self, *, secrets: dict[str, str] | None = None) -> list[str]:
        secrets = secrets or {}
        models = self.models
        sandbox = self.sandbox
        lines = [
            "# Generated by `openfactory up`. Secrets live only in this file.",
            "",
            "# Runtime",
            f"OPENFACTORY_ENV={self.runtime.env}",
            f"OPENFACTORY_AGENT_RUNTIME={self.runtime.agent_runtime}",
            f"OPENFACTORY_API_PORT={self.runtime.api_port}",
            f"OPENFACTORY_COCKPIT_PORT={self.runtime.cockpit_port}",
            "",
            "# Repository connector",
            f"OPENFACTORY_REPO_CONNECTOR={self.repository.connector}",
        ]
        if self.repository.default:
            lines.append(f"OPENFACTORY_REPO_DEFAULT={self.repository.default}")
        if self.repository.default_branch:
            lines.append(f"OPENFACTORY_REPO_DEFAULT_BRANCH={self.repository.default_branch}")
        lines.append(f"OPENFACTORY_PR_REVIEW={1 if self.repository.pr_review else 0}")
        lines += [
            "",
            "# Models",
            f"OPENFACTORY_MODEL_CONNECTOR={models.connector}",
            f"OPENFACTORY_CODER_MODEL={models.coder_alias}",
            f"OPENFACTORY_PLANNER_MODEL={models.planner_alias}",
            f"OPENFACTORY_ZEN_BASE_URL={models.zen_base_url}",
            f"OPENFACTORY_ZEN_CODER_MODEL={models.zen_coder_model}",
            f"OPENFACTORY_ZEN_PLANNER_MODEL={models.zen_planner_model}",
            f"OPENFACTORY_OPENAI_BASE_URL={models.openai_base_url}",
            f"OPENFACTORY_OPENAI_CODER_MODEL={models.openai_coder_model}",
            f"OPENFACTORY_OPENAI_PLANNER_MODEL={models.openai_planner_model}",
            "",
            "# Static checks (gate container before commit and push)",
            f"OPENFACTORY_CHECKS_AUTO={1 if self.checks.auto else 0}",
            f"OPENFACTORY_CHECKS_ATTEMPTS={self.checks.attempts}",
        ]
        if self.checks.checks:
            # The named list is the full-featured source (see docs); the JSON
            # encoding keeps the .env file self-contained.
            lines.append(
                "OPENFACTORY_CHECKS="
                + json.dumps(
                    [check.model_dump(mode="json") for check in self.checks.checks]
                )
            )
        lines += [
            "",
            "# Sandbox",
            f"OPENFACTORY_SANDBOX_IMAGE={sandbox.image}",
            f"OPENFACTORY_SANDBOX_NETWORK={sandbox.network}",
            f"OPENFACTORY_SANDBOX_TIMEOUT={sandbox.timeout}",
            f"OPENFACTORY_SANDBOX_UID={sandbox.uid}",
            f"OPENFACTORY_SANDBOX_GID={sandbox.gid}",
            f"OPENFACTORY_SANDBOX_VIRTUAL_KEYS={1 if sandbox.virtual_keys else 0}",
            f"OPENFACTORY_PLUGIN_PATH={self.plugins.path}",
            "",
            "# Gateway",
            f"LITELLM_MASTER_KEY={secrets.get('LITELLM_MASTER_KEY', 'sk-openfactory-master')}",
            f"LITELLM_DB_PASSWORD={secrets.get('LITELLM_DB_PASSWORD', 'openfactory-local')}",
            f"OPENCODE_API_KEY={secrets.get('OPENCODE_API_KEY', '')}",
            f"OPENFACTORY_OPENAI_API_KEY={secrets.get('OPENFACTORY_OPENAI_API_KEY', '')}",
            f"OPENFACTORY_GITHUB_TOKEN={secrets.get('OPENFACTORY_GITHUB_TOKEN', '')}",
            "",
            "# Cockpit dev proxy",
            "VITE_API_PROXY_TARGET=http://127.0.0.1:8000",
            "",
        ]
        return lines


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


class _ManifestDumper(yaml.SafeDumper):
    """Safe dumper that keeps multiline strings (agent skills) readable."""


def _represent_str(dumper: yaml.Dumper, data: str):
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_ManifestDumper.add_representer(str, _represent_str)


def save_manifest(manifest: Manifest, path: Path | str = str(MANIFEST_PATH)) -> Path:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        yaml.dump(
            manifest.model_dump(mode="json"),
            sort_keys=False,
            Dumper=_ManifestDumper,
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return file


def write_env(path: Path | str, manifest: Manifest, *, secrets: dict[str, str] | None = None) -> Path:
    file = Path(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("\n".join(manifest.env_lines(secrets=secrets)), encoding="utf-8")
    try:
        file.chmod(0o600)
    except OSError:
        pass
    return file
