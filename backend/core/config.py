"""Application settings, loaded from environment variables and an optional local .env."""

from __future__ import annotations

import os
import re
import sys
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from uuid import UUID

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

APP_NAME = "tao"
APP_VERSION = "0.1.0"
DEFAULT_MCP_URL = "https://visvarupa.pages.dev/api/mcp"


class StudioMode(StrEnum):
    DEMO = "demo"
    LIVE = "live"


class StorageKind(StrEnum):
    LOCAL = "local"
    AZURE = "azure"


class LlmProvider(StrEnum):
    AZURE = "azure"  # production default
    OLLAMA = "ollama"  # local development
    GROQ = "groq"  # optional, paid, owner-authorized live validation
    GEMINI = "gemini"  # optional, paid, owner-authorized live validation
    XAI = "xai"  # optional, paid, owner-authorized


class ExecutorKind(StrEnum):
    LOCAL = "local"
    AZURE = "azure"


def default_data_dir() -> Path:
    # Kept outside the (OneDrive-synced) workspace by default; see 06_REVIEW_AND_CHANGELOG.md B8.
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        return Path(os.environ["LOCALAPPDATA"]) / "Tao"
    return Path.home() / ".local" / "share" / APP_NAME


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    studio_public_demo_only: bool = False  # Separate read-only public app and worker kill switch
    studio_mode: StudioMode = StudioMode.DEMO
    studio_replay_enabled: bool = False  # Explicit opt-in for Azure mixed-mode studio
    studio_storage: StorageKind = StorageKind.LOCAL
    studio_executor: ExecutorKind = ExecutorKind.LOCAL
    studio_data_dir: Path = Field(default_factory=default_data_dir)
    log_level: str = "INFO"
    studio_auth: str = "local"
    studio_serving_enabled: bool = True  # Azure bootstrap explicitly sets false
    studio_owner_tenant_id: UUID | None = None
    studio_owner_object_id: UUID | None = None
    studio_allowed_origin: str | None = None

    visvarupa_mcp_url: str = DEFAULT_MCP_URL
    mcp_timeout_seconds: float = Field(default=30.0, gt=0, le=120)
    mcp_max_retries: int = Field(default=3, ge=0, le=6)

    azure_openai_base_url: str | None = None
    azure_openai_deployment: str = "gpt-4.1-mini"
    azure_openai_api_key: SecretStr | None = None

    llm_provider: LlmProvider = LlmProvider.AZURE
    ollama_base_url: str = "http://127.0.0.1:11434/v1/"
    ollama_model: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_model: str | None = None
    groq_api_key: SecretStr | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_model: str | None = None
    gemini_api_key: SecretStr | None = None
    xai_base_url: str = "https://api.x.ai/v1"
    xai_model: str | None = None
    xai_api_key: SecretStr | None = None
    llm_max_calls: int = Field(default=30, ge=1, le=500)
    llm_max_total_tokens: int = Field(default=150_000, ge=1_000, le=5_000_000)
    llm_max_output_tokens: int = Field(default=4_000, ge=256, le=64_000)

    azure_flux_url: str | None = None
    azure_flux_deployment: str = "FLUX.2-pro"
    azure_flux_api_key: SecretStr | None = None

    azure_speech_region: str | None = None
    azure_speech_key: SecretStr | None = None
    azure_speech_voice: str = "en-IN-NeerjaNeural"

    azure_video_base_url: str | None = None
    azure_video_deployment: str | None = None
    enable_animation: bool = False
    max_animated_scenes: int = Field(default=1, ge=0, le=4)

    max_scenes: int = Field(default=8, ge=1, le=40)
    max_research_rounds: int = Field(default=30, ge=1, le=80)
    max_research_calls: int = Field(default=30, ge=1, le=120)
    max_revisions: int = Field(default=2, ge=0, le=5)
    max_target_seconds: int = Field(default=90, ge=15, le=600)

    music_file: Path | None = None

    azure_storage_account: str | None = None
    azure_managed_identity_client_id: UUID | None = None
    azure_blob_container: str = "episodes"
    azure_table_name: str = "Episodes"
    azure_job_resource_id: str | None = None  # Deprecated; never used for dispatch.
    azure_draft_job_resource_id: str | None = None
    azure_produce_job_resource_id: str | None = None
    azure_job_container_name: str = "worker"

    @field_validator(
        "studio_owner_tenant_id",
        "studio_owner_object_id",
        "studio_allowed_origin",
        "azure_openai_base_url",
        "azure_flux_url",
        "azure_speech_region",
        "azure_video_base_url",
        "azure_video_deployment",
        "azure_storage_account",
        "azure_managed_identity_client_id",
        "azure_job_resource_id",
        "azure_draft_job_resource_id",
        "azure_produce_job_resource_id",
        "music_file",
        "azure_openai_api_key",
        "azure_flux_api_key",
        "azure_speech_key",
        "ollama_model",
        "groq_model",
        "groq_api_key",
        "gemini_model",
        "gemini_api_key",
        "xai_model",
        "xai_api_key",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("visvarupa_mcp_url")
    @classmethod
    def _https_only(cls, value: str) -> str:
        if not value.startswith("https://"):
            raise ValueError("VISVARUPA_MCP_URL must be an https:// URL")
        return value

    @field_validator("azure_storage_account")
    @classmethod
    def _account_name(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[a-z0-9]{3,24}", value):
            raise ValueError("Expected a public Azure Storage account name, not a URL")
        return value

    @field_validator("azure_blob_container")
    @classmethod
    def _container_name(cls, value: str) -> str:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", value) or "--" in value:
            raise ValueError("Invalid Azure Blob container name")
        return value

    @field_validator("azure_table_name")
    @classmethod
    def _table_name(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]{2,62}", value):
            raise ValueError("Invalid Azure Table name")
        return value

    @model_validator(mode="after")
    def _cloud_settings_complete(self) -> Settings:
        missing: list[str] = []
        if self.studio_auth not in {"local", "entra"}:
            raise ValueError("STUDIO_AUTH must be local or entra")
        if self.studio_auth == "entra":
            if not self.studio_owner_tenant_id:
                missing.append("STUDIO_OWNER_TENANT_ID")
            if not self.studio_owner_object_id:
                missing.append("STUDIO_OWNER_OBJECT_ID")
        if bool(self.studio_owner_tenant_id) != bool(self.studio_owner_object_id):
            raise ValueError("Configure both owner identity fields or neither")
        if self.studio_storage is StorageKind.AZURE and not self.azure_storage_account:
            missing.append("AZURE_STORAGE_ACCOUNT")
        if self.studio_executor is ExecutorKind.AZURE:
            if not self.azure_draft_job_resource_id:
                missing.append("AZURE_DRAFT_JOB_RESOURCE_ID")
            if not self.azure_produce_job_resource_id:
                missing.append("AZURE_PRODUCE_JOB_RESOURCE_ID")
            if (
                self.azure_draft_job_resource_id
                and self.azure_produce_job_resource_id
                and self.azure_draft_job_resource_id.lower()
                == self.azure_produce_job_resource_id.lower()
            ):
                raise ValueError("Draft and produce must use distinct Azure Jobs")
        if self.studio_replay_enabled and (
            self.studio_storage != StorageKind.AZURE
            or self.studio_executor != ExecutorKind.AZURE
            or self.studio_auth != "entra"
        ):
            raise ValueError(
                "Hosted replay requires Azure storage, Azure jobs and Entra authentication"
            )
        if missing:
            raise ValueError(f"Missing required settings for cloud mode: {', '.join(missing)}")
        return self

    def supported_studio_modes(self) -> tuple[str, ...]:
        if self.studio_mode == StudioMode.LIVE and self.studio_replay_enabled:
            return ("demo", "live")
        return (self.studio_mode.value,)

    def _llm_requirements(self) -> dict[str, object]:
        if self.llm_provider is LlmProvider.OLLAMA:
            return {"OLLAMA_MODEL": self.ollama_model}
        if self.llm_provider is LlmProvider.GROQ:
            return {"GROQ_MODEL": self.groq_model, "GROQ_API_KEY": self.groq_api_key}
        if self.llm_provider is LlmProvider.GEMINI:
            return {"GEMINI_MODEL": self.gemini_model, "GEMINI_API_KEY": self.gemini_api_key}
        if self.llm_provider is LlmProvider.XAI:
            return {"XAI_MODEL": self.xai_model, "XAI_API_KEY": self.xai_api_key}
        return {
            "AZURE_OPENAI_BASE_URL": self.azure_openai_base_url,
            "AZURE_OPENAI_API_KEY": self.azure_openai_api_key,
        }

    def missing_settings_for(self, mode: str) -> list[str]:
        """Settings a live job of ``mode`` needs (06 C3). Demo mode needs none.

        draft   = LLM + Visvarupa MCP (no media credentials).
        produce = LLM + Speech + FLUX, plus the video provider only when animation is enabled.
        """
        required: dict[str, object] = self._llm_requirements()
        if mode == "draft":
            required["VISVARUPA_MCP_URL"] = self.visvarupa_mcp_url
        elif mode == "produce":
            # Actual M6/M7 always use the Azure director and require both URL and key.
            required["AZURE_OPENAI_BASE_URL"] = self.azure_openai_base_url
            required["AZURE_OPENAI_API_KEY"] = self.azure_openai_api_key
            required["AZURE_SPEECH_REGION"] = self.azure_speech_region
            required["AZURE_SPEECH_KEY"] = self.azure_speech_key
            required["AZURE_FLUX_URL"] = self.azure_flux_url
            required["AZURE_FLUX_API_KEY"] = self.azure_flux_api_key
            if self.enable_animation:
                required["AZURE_VIDEO_BASE_URL"] = self.azure_video_base_url
                required["AZURE_VIDEO_DEPLOYMENT"] = self.azure_video_deployment
        else:
            raise ValueError(f"Unknown job mode {mode!r}")
        return [name for name, value in required.items() if not value]


@lru_cache
def get_settings() -> Settings:
    return Settings()
