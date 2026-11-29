from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")
    github_repo: str = Field(default="pallets/click", pattern=r"^[\w-]+/[\w.-]+$")
    github_token: SecretStr | None = None
    ai_provider: Literal["api", "codex"] = "api"
    codex_executable: str = Field(default="codex", min_length=1)
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"
    database_path: str = "devpulse.db"
    sync_days: int = Field(default=28, ge=2, le=90)
