"""Configuration and LLM provider selection (Google AI Studio + OpenRouter)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    openrouter_api_key: str = os.getenv("OPENROUTER_API_KEY", "").strip()
    openrouter_model: str = os.getenv("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite:free").strip()

    supabase_url: str = os.getenv("SUPABASE_URL", "").strip()
    supabase_service_role_key: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()

    tinyfish_api_key: str = os.getenv("TINYFISH_API_KEY", "").strip()
    monid_api_key: str = os.getenv("MONID_API_KEY", "").strip()
    context_dev_api_key: str = os.getenv("CONTEXT_DEV_API_KEY", "").strip()
    tavily_api_key: str = os.getenv("TAVILY_API_KEY", "").strip()
    firecrawl_api_key: str = os.getenv("FIRECRAWL_API_KEY", "").strip()
    jina_api_key: str = os.getenv("JINA_API_KEY", "").strip()
    serper_api_key: str = os.getenv("SERPER_API_KEY", "").strip()
    github_token: str = os.getenv("GITHUB_TOKEN", "").strip()


def get_settings() -> Settings:
    return Settings()


def build_llm_models(settings: Settings | None = None) -> list[Any]:
    """Return ordered list of Pydantic AI model instances (Gemini -> OpenRouter)."""
    cfg = settings or get_settings()
    models: list[Any] = []

    if cfg.gemini_api_key:
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        models.append(GoogleModel(cfg.gemini_model, provider=GoogleProvider(api_key=cfg.gemini_api_key)))

    if cfg.openrouter_api_key:
        from pydantic_ai.models.openrouter import OpenRouterModel
        from pydantic_ai.providers.openrouter import OpenRouterProvider

        models.append(
            OpenRouterModel(
                cfg.openrouter_model,
                provider=OpenRouterProvider(
                    api_key=cfg.openrouter_api_key,
                    app_title="StartupJobsIntelligenceV3",
                ),
            )
        )

    return models
