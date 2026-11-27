from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    github_repo: str = Field(default="pallets/click", pattern=r"^[\w-]+/[\w.-]+$")
    github_token: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"
    database_path: str = "devpulse.db"
    sync_days: int = Field(default=28, ge=2, le=90)
