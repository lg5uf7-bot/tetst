"""Configuration + Dynamic Daily-Updated Model Discovery & Pydantic AI FallbackModel."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any

import httpx
from dotenv import load_dotenv

load_dotenv()

_CACHED_MODEL_BUNDLE: tuple[Any, list[str]] | None = None


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "").strip()  # Optional override
    openrouter_api_key: str = os.getenv("OPENROUTER_API_KEY", "").strip()
    openrouter_model: str = os.getenv("OPENROUTER_MODEL", "").strip()  # Optional override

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


def discover_live_gemini_models(api_key: str) -> list[str]:
    """Query Google AI Studio live catalog so we never get stuck on deprecated model strings."""
    fallback_order = ["gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-2.5-flash-lite"]
    if not api_key:
        return []
    try:
        r = httpx.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            params={"key": api_key, "pageSize": 100},
            timeout=10.0,
        )
        if r.status_code != 200:
            return fallback_order[:2]
        live_names: set[str] = set()
        for m in r.json().get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            mid = str(m.get("name") or "").replace("models/", "")
            # Skip deprecated 2.0/1.5/2.5-pro/2.5-flash and TTS/image models
            if any(x in mid for x in ("tts", "image", "embedding", "aqa", "1.5", "2.0", "live", "veo", "imagen")):
                continue
            if mid in ("gemini-2.5-flash", "gemini-2.5-pro", "gemini-3.5-flash"):
                continue
            live_names.add(mid)

        # Rank high-quota free-tier text/tool models first (flash-lite -> flash)
        def score(mid: str) -> tuple[int, str]:
            if "flash-lite" in mid and "preview" not in mid:
                return (0, mid)
            if "flash" in mid and "preview" not in mid and "pro" not in mid:
                return (1, mid)
            if "flash" in mid:
                return (2, mid)
            return (3, mid)

        ranked = sorted(live_names, key=score)
        # Ensure newest versions come first inside each bucket (e.g. 3.8 > 3.6 > 3.5)
        def ver_key(mid: str) -> tuple[int, float]:
            bucket, _ = score(mid)
            m = re.search(r"gemini-(\d+\.\d+)", mid)
            ver = float(m.group(1)) if m else 0.0
            return (bucket, -ver)

        ranked = sorted(live_names, key=ver_key)
        return ranked[:3] if ranked else fallback_order[:2]
    except Exception:
        return fallback_order[:2]


def discover_live_openrouter_free_models() -> list[str]:
    """Query OpenRouter's live daily-updated catalog for $0 models supporting tool calling."""
    try:
        r = httpx.get(
            "https://openrouter.ai/api/v1/models",
            params={"supported_parameters": "tools"},
            timeout=12.0,
        )
        if r.status_code != 200:
            return ["openrouter/free"]
        candidates: list[tuple[int, str]] = []
        for m in r.json().get("data") or []:
            pricing = m.get("pricing") or {}
            if str(pricing.get("prompt")) != "0" or str(pricing.get("completion")) != "0":
                continue
            mid = str(m.get("id") or "")
            if not mid or mid == "openrouter/free":
                continue
            params = set(m.get("supported_parameters") or [])
            ctx = int(m.get("context_length") or 0)
            if ctx < 32000:
                continue
            # Prefer strong models with structured_outputs + large size/context
            rank = 0
            if "structured_outputs" in params:
                rank -= 50
            if any(k in mid for k in ("nemotron-3-ultra", "nemotron-3.5-super", "qwen", "llama", "deepseek", "gemma-4-31b")):
                rank -= 30
            if "nano" in mid or "1.7b" in mid:
                rank += 20
            candidates.append((rank, mid))

        candidates.sort(key=lambda x: (x[0], x[1]))
        picked = [mid for _, mid in candidates[:4]]
        # Always include OpenRouter's official live free router as final safety net
        if "openrouter/free" not in picked:
            picked.append("openrouter/free")
        return picked
    except Exception:
        return ["openrouter/free"]


def build_fallback_model(settings: Settings | None = None, force_refresh: bool = False) -> tuple[Any | None, list[str]]:
    """Build a Pydantic AI FallbackModel chaining live Google AI Studio + OpenRouter free models."""
    global _CACHED_MODEL_BUNDLE
    if _CACHED_MODEL_BUNDLE is not None and not force_refresh:
        return _CACHED_MODEL_BUNDLE

    cfg = settings or get_settings()
    models: list[Any] = []
    labels: list[str] = []

    if cfg.gemini_api_key:
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        g_prov = GoogleProvider(api_key=cfg.gemini_api_key)
        g_ids = [cfg.gemini_model] if cfg.gemini_model else discover_live_gemini_models(cfg.gemini_api_key)
        for gid in g_ids:
            models.append(GoogleModel(gid, provider=g_prov))
            labels.append(f"google:{gid}")

    if cfg.openrouter_api_key:
        from pydantic_ai.models.openrouter import OpenRouterModel
        from pydantic_ai.providers.openrouter import OpenRouterProvider

        or_prov = OpenRouterProvider(api_key=cfg.openrouter_api_key, app_title="StartupJobsIntelV3")
        or_ids = [cfg.openrouter_model] if cfg.openrouter_model else discover_live_openrouter_free_models()
        for oid in or_ids:
            models.append(OpenRouterModel(oid, provider=or_prov))
            labels.append(f"openrouter:{oid}")

    if not models:
        _CACHED_MODEL_BUNDLE = (None, [])
        return _CACHED_MODEL_BUNDLE

    if len(models) == 1:
        _CACHED_MODEL_BUNDLE = (models[0], labels)
        return _CACHED_MODEL_BUNDLE

    from pydantic_ai.exceptions import ContentFilterError, ModelAPIError, OutputTokenLimitExceeded
    from pydantic_ai.models.fallback import FallbackModel

    fb = FallbackModel(
        models[0],
        *models[1:],
        fallback_on=(ModelAPIError, ContentFilterError, OutputTokenLimitExceeded),
    )
    _CACHED_MODEL_BUNDLE = (fb, labels)
    return _CACHED_MODEL_BUNDLE
