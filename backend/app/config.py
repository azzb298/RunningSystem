from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        extra="ignore",
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "test", "production"] = "development"
    auth_mode: Literal["mock", "wechat"] = "mock"
    release_stage: Literal["free_run", "core", "legacy"] = "free_run"
    pet_enabled: bool = False
    pet_drop_probability: float = Field(default=0.35, ge=0, le=1)
    pet_energy_per_km: int = Field(default=10, ge=1, le=10000)
    pet_hatch_energy: int = Field(default=30, ge=1)
    pet_youth_energy: int = Field(default=50, ge=1)
    pet_archive_energy: int = Field(default=100, ge=1)
    llm_provider: Literal["mock", "openai-compatible"] = "mock"
    llm_api_base: str = ""
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = ""
    llm_timeout_seconds: float = Field(default=15, gt=0, le=30)
    llm_daily_calls: int = Field(default=20, ge=0, le=1000)
    llm_daily_tokens: int = Field(default=30000, ge=0, le=1000000)
    database_url: str = ""
    token_signing_key: str = ""
    wechat_app_id: str = ""
    wechat_app_secret: str = ""
    allowed_origins: list[str] = ["http://localhost:5173"]

    @model_validator(mode="after")
    def production_requirements(self) -> "Settings":
        if self.app_env == "production":
            if self.pet_enabled:
                raise ValueError("Pet prototype rules are development/test only")
            if self.auth_mode == "mock" or (
                self.release_stage == "legacy" and self.llm_provider == "mock"
            ):
                raise ValueError("Production cannot use mock adapters")
            if not self.database_url:
                raise ValueError("Production requires a database")
            if len(self.token_signing_key) < 32:
                raise ValueError("Production requires a signing key of 32+ characters")
            if not self.wechat_app_id or not self.wechat_app_secret:
                raise ValueError("Production requires WeChat credentials")
            if "*" in self.allowed_origins:
                raise ValueError("Production cannot use wildcard CORS")
            if self.release_stage == "legacy" and (
                not self.llm_api_base.startswith("https://")
                or not self.llm_api_key.get_secret_value()
                or not self.llm_model
            ):
                raise ValueError(
                    "Production requires an HTTPS model endpoint and credentials"
                )
        return self
