"""Configuration + Direct LiteLLM Router with Dynamic Daily Free Model Discovery & Cooldowns."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any

import httpx
import litellm
from dotenv import load_dotenv
from litellm import Router

load_dotenv()

# Ensure unsupported params (e.g. strict response_format on certain free models) never crash calls
litellm.drop_params = True
litellm.suppress_debug_info = True

_CACHED_ROUTER: tuple[Router | None, list[str]] | None = None


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "").strip()
    gemini_model: str = os.getenv("GEMINI_MODEL", "").strip()
    openrouter_api_key: str = os.getenv("OPENROUTER_API_KEY", "").strip()
    openrouter_model: str = os.getenv("OPENROUTER_MODEL", "").strip()

    supabase_url: str = os.getenv("SUPABASE_URL", "").strip()
    supabase_service_role_key: str = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()

    tinyfish_api_key: str = os.getenv("TINYFISH_API_KEY", "").strip()
    monid_api_key: str = os.getenv("MONID_API_KEY", "").strip()
    tavily_api_key: str = os.getenv("TAVILY_API_KEY", "").strip()
    firecrawl_api_key: str = os.getenv("FIRECRAWL_API_KEY", "").strip()
    jina_api_key: str = os.getenv("JINA_API_KEY", "").strip()
    serper_api_key: str = os.getenv("SERPER_API_KEY", "").strip()
    github_token: str = os.getenv("GITHUB_TOKEN", "").strip()


@dataclass
class RunTelemetry:
    """Tracks every error visibly so nothing is hidden from GitHub Actions or Supabase."""

    llm_ok: int = 0
    llm_failed: int = 0
    llm_errors: list[str] = field(default_factory=list)
    tool_errors: list[str] = field(default_factory=list)
    tinysearch_calls: int = 0
    tinysearch_ok: int = 0
    mdfromx_ok: int = 0
    github_user_ok: int = 0

    def record_llm_error(self, msg: str) -> None:
        self.llm_failed += 1
        clean = re.sub(r"\s+", " ", msg).strip()[:220]
        if clean and clean not in self.llm_errors and len(self.llm_errors) < 12:
            self.llm_errors.append(clean)

    def record_tool_error(self, tool: str, msg: str) -> None:
        clean = f"{tool}: {re.sub(r'\\s+', ' ', msg).strip()[:160]}"
        if clean not in self.tool_errors and len(self.tool_errors) < 12:
            self.tool_errors.append(clean)

    def summary(self) -> str:
        parts = [
            f"llm_ok={self.llm_ok}",
            f"llm_failed={self.llm_failed}",
            f"tinysearch={self.tinysearch_ok}/{self.tinysearch_calls}",
            f"mdfromx_ok={self.mdfromx_ok}",
            f"gh_user_ok={self.github_user_ok}",
        ]
        if self.llm_errors:
            parts.append(f"llm_errors={self.llm_errors[:3]}")
        if self.tool_errors:
            parts.append(f"tool_errors={self.tool_errors[:3]}")
        return " | ".join(parts)[:900]


def get_settings() -> Settings:
    return Settings()


def discover_live_gemini_models(api_key: str) -> list[str]:
    """Query Google AI Studio live catalog for active text/tool models."""
    fallback_order = ["gemini-flash-latest", "gemini-flash-lite-latest", "gemini-3.5-flash-lite"]
    if not api_key:
        return []
    try:
        r = httpx.get(
            "https://generativelanguage.googleapis.com/v1beta/models",
            params={"key": api_key, "pageSize": 100},
            timeout=10.0,
        )
        if r.status_code != 200:
            return fallback_order
        live_names: set[str] = set()
        for m in r.json().get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            mid = str(m.get("name") or "").replace("models/", "")
            if any(x in mid for x in ("tts", "image", "embedding", "aqa", "1.5", "2.0", "live", "veo", "imagen", "robotics", "computer-use")):
                continue
            if mid in ("gemini-2.5-flash", "gemini-2.5-pro", "gemini-3.5-flash"):
                continue
            live_names.add(mid)

        def ver_key(mid: str) -> tuple[int, float]:
            bucket = 0 if ("flash-lite" in mid and "preview" not in mid) else (1 if ("flash" in mid and "pro" not in mid) else 2)
            mm = re.search(r"gemini-(\d+\.\d+)", mid)
            ver = float(mm.group(1)) if mm else 0.0
            return (bucket, -ver)

        ranked = sorted(live_names, key=ver_key)
        return ranked[:3] if ranked else fallback_order
    except Exception:
        return fallback_order


def discover_live_openrouter_free_models() -> list[str]:
    """Query OpenRouter live catalog for $0 models supporting tool calling."""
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
        if "openrouter/free" not in picked:
            picked.append("openrouter/free")
        return picked
    except Exception:
        return ["openrouter/free"]


def build_litellm_router(settings: Settings | None = None, force_refresh: bool = False) -> tuple[Router | None, list[str]]:
    """Build direct LiteLLM Router with RPM limits, 429 cooldowns, and cross-provider fallbacks."""
    global _CACHED_ROUTER
    if _CACHED_ROUTER is not None and not force_refresh:
        return _CACHED_ROUTER

    cfg = settings or get_settings()
    model_list: list[dict[str, Any]] = []
    labels: list[str] = []

    if cfg.gemini_api_key:
        g_ids = [cfg.gemini_model] if cfg.gemini_model else discover_live_gemini_models(cfg.gemini_api_key)
        for idx, gid in enumerate(g_ids):
            model_list.append(
                {
                    "model_name": "free-primary" if idx == 0 else "free-secondary",
                    "litellm_params": {
                        "model": f"gemini/{gid}",
                        "api_key": cfg.gemini_api_key,
                        "rpm": 10 if "lite" in gid else 4,
                    },
                }
            )
            labels.append(f"gemini/{gid}")

    if cfg.openrouter_api_key:
        or_ids = [cfg.openrouter_model] if cfg.openrouter_model else discover_live_openrouter_free_models()
        for idx, oid in enumerate(or_ids):
            group = "free-primary" if not cfg.gemini_api_key and idx == 0 else ("free-openrouter" if oid != "openrouter/free" else "free-auto-net")
            model_list.append(
                {
                    "model_name": group,
                    "litellm_params": {
                        "model": f"openrouter/{oid}",
                        "api_key": cfg.openrouter_api_key,
                        "rpm": 12,
                    },
                }
            )
            labels.append(f"openrouter/{oid}")

    if not model_list:
        _CACHED_ROUTER = (None, [])
        return _CACHED_ROUTER

    present_groups = {m["model_name"] for m in model_list}
    fallbacks: list[dict[str, list[str]]] = []
    chain = [g for g in ("free-primary", "free-secondary", "free-openrouter", "free-auto-net") if g in present_groups]
    if len(chain) >= 2:
        fallbacks.append({chain[0]: chain[1:]})

    router = Router(
        model_list=model_list,
        fallbacks=fallbacks,
        routing_strategy="simple-shuffle",
        num_retries=1,
        allowed_fails=1,
        cooldown_time=120,
        retry_after=2,
        timeout=45.0,
        enable_pre_call_checks=True,
    )
    _CACHED_ROUTER = (router, labels)
    return _CACHED_ROUTER
