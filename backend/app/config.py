from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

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
    plan_generation_enabled: bool = False
    plan_generation_lease_seconds: int = Field(default=300, ge=30, le=1800)
    plan_rag_top_k: int = Field(default=5, ge=1, le=20)
    plan_rag_min_score: float | None = Field(default=None, ge=0, le=1)
    embedding_provider: Literal["disabled", "openai-compatible"] = "disabled"
    embedding_api_base: str = ""
    embedding_api_key: SecretStr = SecretStr("")
    embedding_model: str = ""
    embedding_revision: str = ""
    embedding_dimensions: int | None = Field(default=None, ge=1, le=2000)
    embedding_timeout_seconds: float = Field(default=15, gt=0, le=30)
    daily_fortune_weather_url: str = ""
    daily_fortune_air_quality_url: str = ""
    daily_fortune_timeout_seconds: float = Field(default=5, gt=0, le=15)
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

    @model_validator(mode="after")
    def embedding_requirements(self) -> "Settings":
        if self.embedding_provider == "disabled":
            return self
        if not self.embedding_api_base:
            raise ValueError("Embedding provider requires an API base")
        if not self.embedding_api_key.get_secret_value():
            raise ValueError("Embedding provider requires an API key")
        if not self.embedding_model.strip():
            raise ValueError("Embedding provider requires a model")
        if not self.embedding_revision.strip():
            raise ValueError("Embedding provider requires a revision")
        if self.embedding_dimensions is None:
            raise ValueError("Embedding provider requires explicit dimensions")
        base = self.embedding_api_base
        try:
            parts = urlsplit(base)
        except ValueError:
            raise ValueError(
                "Embedding API base must be an absolute HTTPS URL"
            ) from None
        if (
            parts.scheme != "https"
            or not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.query
            or parts.fragment
            or "?" in base
            or "#" in base
        ):
            raise ValueError("Embedding API base must be an absolute HTTPS URL")
        return self
