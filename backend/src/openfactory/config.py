"""Environment-driven configuration.

`OPENFACTORY_*` variables map to snake_case fields. Compose sets absolute paths;
local development uses repo-relative defaults.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="OPENFACTORY_",
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: str = "dev"

    # Persistence
    db_path: Path = Path("./data/openfactory.db")
    checkpoints_path: Path | None = None

    # Workspaces
    workspaces_dir: Path = Path("./data/workspaces")
    # Host-side path that mirrors workspaces_dir. Needed when the backend runs in
    # a container but spawns sandbox containers via the Docker socket.
    host_workspaces_dir: Path | None = None
    fixture_repo: Path = Path("./fixtures/demo-repo")

    # Agent
    fake_agent: bool = True
    fake_ask: bool = True
    coder_model: str = "factory/coder"
    planner_model: str = "factory/planner"

    # Models / connectors
    model_connector: str = "opencode-zen"
    zen_base_url: str = "https://opencode.ai/zen/v1"
    zen_coder_model: str = "gpt-5.3-codex"
    zen_planner_model: str = "claude-haiku-4-5"
    openai_base_url: str = "https://api.openai.com/v1"
    openai_coder_model: str = "gpt-4.1"
    openai_planner_model: str = "gpt-4.1-mini"

    # Sandbox
    sandbox_image: str = "openfactory-sandbox:dev"
    sandbox_network: str = "openfactory-sandbox"
    sandbox_litellm_base_url: str = "http://litellm:4000/v1"
    sandbox_timeout: int = 1800
    sandbox_uid: int = 1000
    sandbox_gid: int = 1000

    # Gateway credentials. These keep their conventional names (no prefix) so
    # LiteLLM and the CLI can share them with the rest of the stack.
    opencode_api_key: str | None = Field(default=None, validation_alias="OPENCODE_API_KEY")
    litellm_base_url: str = "http://localhost:4000"
    litellm_master_key: str = Field(
        default="sk-openfactory-master", validation_alias="LITELLM_MASTER_KEY"
    )

    @property
    def checkpoints_db(self) -> Path:
        return self.checkpoints_path or self.db_path.with_name("checkpoints.db")

    def ensure_dirs(self) -> None:
        for path in (self.db_path.parent, self.workspaces_dir, self.checkpoints_db.parent):
            path.mkdir(parents=True, exist_ok=True)

    def host_workspace_for(self, local_workspace: Path) -> Path:
        """Map a container-side workspace path to the host path Docker must mount."""
        if self.host_workspaces_dir is None:
            return local_workspace.resolve()
        try:
            rel = local_workspace.resolve().relative_to(self.workspaces_dir.resolve())
        except ValueError:
            return local_workspace.resolve()
        return (self.host_workspaces_dir / rel).resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()
