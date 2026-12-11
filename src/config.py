"""Configuration + Direct LiteLLM Router with Usage-Based Multi-Model Rotation & Rich Audit Telemetry."""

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


def _env(key: str, default: str = "") -> str:
    return os.getenv(key, default).strip()


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _env("GEMINI_MODEL"))
    openrouter_api_key: str = field(default_factory=lambda: _env("OPENROUTER_API_KEY"))
    openrouter_model: str = field(default_factory=lambda: _env("OPENROUTER_MODEL"))

    supabase_url: str = field(default_factory=lambda: _env("SUPABASE_URL"))
    supabase_service_role_key: str = field(default_factory=lambda: _env("SUPABASE_SERVICE_ROLE_KEY"))

    tinyfish_api_key: str = field(default_factory=lambda: _env("TINYFISH_API_KEY"))
    monid_api_key: str = field(default_factory=lambda: _env("MONID_API_KEY"))
    tavily_api_key: str = field(default_factory=lambda: _env("TAVILY_API_KEY"))
    firecrawl_api_key: str = field(default_factory=lambda: _env("FIRECRAWL_API_KEY"))
    jina_api_key: str = field(default_factory=lambda: _env("JINA_API_KEY"))
    context_dev_api_key: str = field(default_factory=lambda: _env("CONTEXT_DEV_API_KEY"))
    serper_api_key: str = field(default_factory=lambda: _env("SERPER_API_KEY"))
    github_token: str = field(default_factory=lambda: _env("GITHUB_TOKEN"))

    # Alerting & Reporting (Notion Databases/Pages + Telegram + Optional Linear)
    telegram_bot_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN"))
    telegram_chat_id: str = field(default_factory=lambda: _env("TELEGRAM_CHAT_ID"))
    notion_api_key: str = field(default_factory=lambda: _env("NOTION_API_KEY"))
    notion_database_id: str = field(default_factory=lambda: _env("NOTION_DATABASE_ID"))
    notion_parent_page_id: str = field(default_factory=lambda: _env("NOTION_PARENT_PAGE_ID"))
    linear_api_key: str = field(default_factory=lambda: _env("LINEAR_API_KEY"))
    linear_project_id: str = field(default_factory=lambda: _env("LINEAR_PROJECT_ID"))
    linear_team_id: str = field(default_factory=lambda: _env("LINEAR_TEAM_ID"))
    linear_issue_id: str = field(default_factory=lambda: _env("LINEAR_ISSUE_ID"))
    linear_parent_document_id: str = field(default_factory=lambda: _env("LINEAR_PARENT_DOCUMENT_ID"))
    linear_template_document_id: str = field(default_factory=lambda: _env("LINEAR_TEMPLATE_DOCUMENT_ID"))
    linear_template_path: str = field(default_factory=lambda: _env("LINEAR_TEMPLATE_PATH", "templates/linear_run_report.md"))


@dataclass
class RunTelemetry:
    """Tracks models, tokens, rate limits, per-tool/API calls, per-startup traces, and errors."""

    llm_ok: int = 0
    llm_failed: int = 0
    llm_errors: list[str] = field(default_factory=list)
    tool_errors: list[str] = field(default_factory=list)
    models_used: dict[str, int] = field(default_factory=dict)
    tokens_by_model: dict[str, dict[str, int]] = field(default_factory=dict)
    tool_stats: dict[str, dict[str, int]] = field(default_factory=dict)
    startup_traces: list[dict[str, Any]] = field(default_factory=list)
    router_models_configured: list[str] = field(default_factory=list)
    prompt_tokens_total: int = 0
    completion_tokens_total: int = 0
    total_tokens: int = 0
    rate_limit_hits: int = 0
    timeout_hits: int = 0
    tinysearch_calls: int = 0
    tinysearch_ok: int = 0
    mdfromx_ok: int = 0
    github_user_ok: int = 0

    def _model_bucket(self, model: str) -> dict[str, int]:
        m = (model or "unknown").split("/")[-1][:45]
        return self.tokens_by_model.setdefault(
            m,
            {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "errors": 0, "rate_limits": 0, "timeouts": 0},
        )

    def record_llm_usage(
        self, model: str, prompt_tokens: int = 0, completion_tokens: int = 0, total_tokens: int = 0
    ) -> None:
        m = (model or "unknown").split("/")[-1][:45]
        b = self._model_bucket(m)
        b["calls"] += 1
        b["prompt_tokens"] += int(prompt_tokens or 0)
        b["completion_tokens"] += int(completion_tokens or 0)
        tot = int(total_tokens or ((prompt_tokens or 0) + (completion_tokens or 0)))
        b["total_tokens"] += tot
        self.prompt_tokens_total += int(prompt_tokens or 0)
        self.completion_tokens_total += int(completion_tokens or 0)
        self.total_tokens += tot

    def record_llm_ok(
        self, model: str, prompt_tokens: int = 0, completion_tokens: int = 0, total_tokens: int = 0
    ) -> None:
        self.llm_ok += 1
        m = (model or "unknown").split("/")[-1][:45]
        self.models_used[m] = self.models_used.get(m, 0) + 1
        if prompt_tokens or completion_tokens or total_tokens:
            self.record_llm_usage(model, prompt_tokens, completion_tokens, total_tokens)

    def record_llm_retry(self, kind: str, model: str = "") -> None:
        if kind == "rate_limit":
            self.rate_limit_hits += 1
            if model:
                self._model_bucket(model)["rate_limits"] += 1
        elif kind == "timeout":
            self.timeout_hits += 1
            if model:
                self._model_bucket(model)["timeouts"] += 1

    def record_llm_error(self, msg: str, model: str = "") -> None:
        self.llm_failed += 1
        if model:
            self._model_bucket(model)["errors"] += 1
        clean = re.sub(r"\s+", " ", msg).strip()[:220]
        if clean and clean not in self.llm_errors and len(self.llm_errors) < 16:
            self.llm_errors.append(clean)

    def record_tool_call(self, tool: str, ok: bool = True, msg: str = "") -> None:
        s = self.tool_stats.setdefault(tool, {"calls": 0, "ok": 0, "errors": 0})
        s["calls"] += 1
        if ok:
            s["ok"] += 1
        else:
            s["errors"] += 1
            if msg:
                self.record_tool_error(tool, msg)

    def record_tool_error(self, tool: str, msg: str) -> None:
        cleaned_msg = re.sub(r"\s+", " ", msg).strip()[:160]
        clean = f"{tool}: {cleaned_msg}"
        if clean not in self.tool_errors and len(self.tool_errors) < 16:
            self.tool_errors.append(clean)

    def add_startup_trace(self, trace: dict[str, Any]) -> None:
        self.startup_traces.append(trace)

    def to_report_dict(self) -> dict[str, Any]:
        return {
            "llm": {
                "ok": self.llm_ok,
                "failed": self.llm_failed,
                "rate_limit_hits": self.rate_limit_hits,
                "timeout_hits": self.timeout_hits,
                "prompt_tokens": self.prompt_tokens_total,
                "completion_tokens": self.completion_tokens_total,
                "total_tokens": self.total_tokens,
                "router_models_configured": self.router_models_configured,
                "models_used": self.models_used,
                "tokens_by_model": self.tokens_by_model,
                "errors": self.llm_errors,
            },
            "tools": self.tool_stats,
            "tool_errors": self.tool_errors,
            "startups": self.startup_traces,
        }

    def summary(self) -> str:
        parts = [
            f"llm_ok={self.llm_ok}",
            f"llm_failed={self.llm_failed}",
            f"tokens={self.total_tokens}",
            f"rl={self.rate_limit_hits}",
            f"to={self.timeout_hits}",
            f"models={self.models_used}",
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


def _gemini_rpm_tpm(model_id: str) -> tuple[int, int]:
    """Conservative free-tier RPM/TPM budget per Gemini model so LiteLLM rotates before hitting 429."""
    mid = model_id.lower()
    if "flash-lite" in mid:
        return 12, 200_000
    if "flash" in mid:
        return 8, 200_000
    if "pro" in mid:
        return 3, 120_000
    return 6, 150_000


def discover_live_gemini_models(api_key: str) -> list[str]:
    """Query Google AI Studio live catalog and return ALL active free generative text/tool models."""
    fallback_order = [
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
        "gemini-flash-lite-latest",
        "gemini-flash-latest",
    ]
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
            if any(
                x in mid
                for x in (
                    "tts", "image", "embedding", "aqa", "1.5", "2.0", "live",
                    "veo", "imagen", "robotics", "computer-use", "gemma", "deep-research",
                )
            ):
                continue
            if re.search(r"-(?:00\d|exp)$", mid):
                continue
            live_names.add(mid)

        def ver_key(mid: str) -> tuple[int, float, int]:
            bucket = 0 if ("flash-lite" in mid and "preview" not in mid) else (1 if ("flash" in mid and "pro" not in mid) else 2)
            mm = re.search(r"gemini-(\d+\.\d+)", mid)
            ver = float(mm.group(1)) if mm else 0.0
            is_prev = 1 if "preview" in mid else 0
            return (bucket, -ver, is_prev)

        ranked = sorted(live_names, key=ver_key)
        return ranked[:10] if ranked else fallback_order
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
            if re.search(r"(?:^|[-:/])(?:0\.5b|1b|1\.5b|1\.7b|2b|3b|nano)(?:$|[-:])", mid.lower()):
                continue
            rank = 0
            if "structured_outputs" in params:
                rank -= 50
            if any(k in mid for k in ("nemotron-3-ultra", "nemotron-3.5-super", "qwen", "llama", "deepseek", "gemma-4-31b")):
                rank -= 30
            candidates.append((rank, mid))

        candidates.sort(key=lambda x: (x[0], x[1]))
        picked = [mid for _, mid in candidates[:4]]
        if "openrouter/free" not in picked:
            picked.append("openrouter/free")
        return picked
    except Exception:
        return ["openrouter/free"]


def build_litellm_router(settings: Settings | None = None, force_refresh: bool = False) -> tuple[Router | None, list[str]]:
    """
    Build direct LiteLLM Router with usage-based-routing-v2 + per-model RPM/TPM pre-call checks.
    All discovered Gemini and OpenRouter free models share 'free-pool' so LiteLLM balances across BOTH providers.
    """
    global _CACHED_ROUTER
    if _CACHED_ROUTER is not None and not force_refresh:
        return _CACHED_ROUTER

    cfg = settings or get_settings()
    model_list: list[dict[str, Any]] = []
    labels: list[str] = []

    if cfg.gemini_api_key:
        g_ids = [cfg.gemini_model] if cfg.gemini_model else discover_live_gemini_models(cfg.gemini_api_key)
        for idx, gid in enumerate(g_ids):
            rpm, tpm = _gemini_rpm_tpm(gid)
            safe_id = re.sub(r"[^A-Za-z0-9_-]+", "-", f"gem-{idx}-{gid}")
            model_list.append(
                {
                    "model_name": "free-pool",
                    "litellm_params": {
                        "model": f"gemini/{gid}",
                        "api_key": cfg.gemini_api_key,
                        "rpm": rpm,
                        "tpm": tpm,
                    },
                    "model_info": {"id": safe_id},
                }
            )
            labels.append(f"gemini/{gid}(rpm={rpm})")

    if cfg.openrouter_api_key:
        or_ids = [cfg.openrouter_model] if cfg.openrouter_model else discover_live_openrouter_free_models()
        for idx, oid in enumerate(or_ids):
            is_auto = oid == "openrouter/free"
            safe_id = "or-auto" if is_auto else re.sub(r"[^A-Za-z0-9_-]+", "-", f"or-{idx}-{oid}")
            model_list.append(
                {
                    "model_name": "free-auto-net" if is_auto else "free-pool",
                    "litellm_params": {
                        "model": f"openrouter/{oid}",
                        "api_key": cfg.openrouter_api_key,
                        "rpm": 10 if is_auto else 5,
                        "tpm": 150_000,
                    },
                    "model_info": {"id": safe_id},
                }
            )
            labels.append(f"openrouter/{oid}(rpm={10 if is_auto else 5})")

    if not model_list:
        _CACHED_ROUTER = (None, [])
        return _CACHED_ROUTER

    present_groups = {m["model_name"] for m in model_list}
    fallbacks: list[dict[str, list[str]]] = []
    if "free-pool" in present_groups and "free-auto-net" in present_groups:
        fallbacks.append({"free-pool": ["free-auto-net"]})

    router = Router(
        model_list=model_list,
        fallbacks=fallbacks,
        routing_strategy="usage-based-routing-v2",
        enable_pre_call_checks=True,
        num_retries=1,
        allowed_fails=2,
        cooldown_time=25,
        retry_after=1,
        timeout=28.0,
    )
    _CACHED_ROUTER = (router, labels)
    return _CACHED_ROUTER
