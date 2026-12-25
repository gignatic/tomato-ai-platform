from __future__ import annotations

import os
from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_env: str = "development"
    enable_eval_hooks: bool = True
    use_mock_providers: bool = False

    # Storage
    database_url: str = "sqlite:///./tomato_ai.db"
    redis_url: str = ""

    # Admin auth
    admin_api_key: str = "tomato-admin-secret-change-me"

    # LLM Provider Keys
    groq_api_key: str = ""
    gemini_api_key: str = ""
    openai_api_key: str = ""
    openrouter_api_key: str = ""

    # Model overrides
    groq_default_model: str = "llama-3.1-8b-instant"
    groq_quality_model: str = "llama-3.3-70b-versatile"
    gemini_default_model: str = "gemini-2.0-flash"
    gemini_quality_model: str = "gemini-2.5-pro-preview-03-25"
    openai_default_model: str = "gpt-4o-mini"

    # Semantic Cache
    cache_enabled: bool = True
    cache_similarity_threshold: float = 0.88
    cache_ttl_seconds: int = 3600

    # Circuit Breaker
    cb_failure_threshold: int = 3
    cb_recovery_timeout_seconds: int = 30

    # Routing / Retry
    provider_timeout_seconds: float = 25.0
    max_retries_per_provider: int = 2
    retry_backoff_base_seconds: float = 0.15

    # Shadow traffic
    shadow_traffic_enabled: bool = False
    shadow_provider: str = "gemini"
    shadow_sample_rate: float = 0.2

    # Currency
    usd_to_inr: float = 85.0

    # Service URLs
    gateway_url: str = "http://localhost:8000"
    control_plane_url: str = "http://localhost:8001"
    trace_stream_key: str = "tomato:traces"

    @property
    def is_postgres(self) -> bool:
        return self.database_url.startswith("postgres")

    def configured_providers(self) -> list[str]:
        if self.use_mock_providers:
            return ["groq", "gemini"]
        providers: list[str] = []
        if self.groq_api_key:
            providers.append("groq")
        if self.gemini_api_key:
            providers.append("gemini")
        if self.openai_api_key:
            providers.append("openai")
        if self.openrouter_api_key:
            providers.append("openrouter")
        return providers


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
