from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings, read from environment variables or a `.env` file.

    Environment variables take precedence over `.env`.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://clinic:clinic@localhost:5434/clinic"

    # Clinic policy: cancelling with less notice than this is a "late cancellation".
    cancellation_notice_hours: int = 24

    # Local models for clinic-info search (fastembed, ONNX on CPU, no API key).
    # Downloaded once (~800 MB) into the cache directory. Chosen by measurement:
    # see scripts/compare_search_models.py and the README's retrieval section.
    embedding_model: str = "BAAI/bge-base-en-v1.5"
    rerank_model: str = "BAAI/bge-reranker-v2-m3-int8"
    model_cache_dir: str = "~/.cache/clinic-voice-agent/models"

    # Voice pipeline (Phase 2).
    livekit_url: str | None = None
    livekit_api_key: SecretStr | None = None
    livekit_api_secret: SecretStr | None = None
    deepgram_api_key: SecretStr | None = None
    cartesia_api_key: SecretStr | None = None

    # Which LLM runs the receptionist.
    llm_provider: Literal["groq", "claude"] = "groq"
    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-120b"
    anthropic_api_key: SecretStr | None = None
    claude_model: str = "claude-sonnet-5-5"

    # Optional link to AgentOS (Phase 6): approvals go there instead of the local queue.
    agentos_mcp_url: str | None = None
    agentos_api_key: SecretStr | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
