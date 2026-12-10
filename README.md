# Startup Jobs Intelligence v3.3 (Modular Tools, Separated Prompts, Unified LiteLLM Pool & Visible Telemetry)

Lean, free-first startup, founder/CEO, and jobs intelligence pipeline:
- **Unified `litellm.Router` Pool (`src/config.py`):** Queries Google AI Studio (`/v1beta/models`) and OpenRouter (`/api/v1/models?supported_parameters=tools`) live at startup for `$0` models, combines both providers inside `free-pool` with per-model RPM/TPM budgets (`usage-based-routing-v2` + `enable_pre_call_checks=True`), `allowed_fails=2` + `cooldown_time=25s`, and `openrouter/free` as overflow.
- **Full YC Seed Eligibility (`scripts/discover_daily.py`):** Processes all YC companies with valid domains sequentially (`Semaphore(1)`), including `Inactive`, `Dead`, and `Acquired` companies (filtered only by `--limit`, `--slugs`, and `--hiring-only`).
- **Modular Free Tools (`src/tools/`):**
  - `src/tools/base.py`: `FreeToolkitBase` + shared normalizers (`clean_domain`, `clean_plain_text`, `clean_person_name`, `classify_social_url`, `sha256_text`).
  - `src/tools/yc.py`: `yc-oss` catalog + YC `data-page` JSON extraction.
  - `src/tools/website.py`: Local HTML parser (`selectolax`, `trafilatura`, `extruct` JSON-LD) + TinyFetch / Jina Reader / Firecrawl markdown waterfall.
  - `src/tools/search.py`: Web search waterfall (TinySearch -> Tavily -> Serper -> `ddgs`) + optional Monid LinkedIn search.
  - `src/tools/x_profile.py`: Zero-key public X profiles via `mdfromx.com` (primary) and `xcrap.cc` (fallback).
  - `src/tools/github.py`: Verified GitHub org star/license inspection + explicit GitHub user lookup (no blind guessing).
  - `src/tools/wikipedia.py`: Domain-verified Wikipedia founder/executive infobox lookup.
  - *(Backward-compatible shim retained in `src/free_tools.py`.)*
- **Separated Engineering-Grade Prompts (`src/prompts/`):**
  - `src/prompts/startup_classifier.py`: `SYSTEM_PROMPT` & `TOOLS_SCHEMA` for Sub-Agent 1 (taxonomy, funding, `is_open_source` strictness, SEO/AEO).
  - `src/prompts/ats_careers.py`: `SYSTEM_PROMPT` & `TOOLS_SCHEMA` for Sub-Agent 2 (domain-verified ATS vs native careers).
  - `src/prompts/founders_ceo.py`: `SYSTEM_PROMPT` & `TOOLS_SCHEMA` for Sub-Agent 3 (multi-founder + CEO coverage, zero hallucination).
- **Visible Error & Token Telemetry (`github_action_runs`):** Records `status` (`success | partial_failure | failed`), per-model token usage (`prompt_tokens`, `completion_tokens`, `total_tokens`), rate-limit/timeout retries, per-tool/API call counts, and per-startup latency traces in `github_action_runs.run_report` (JSONB) + `notes`, and exports `exports/run_report.json`.
- **Clean Jobs & Anti-Collision ATS Engine (`src/ats_engine.py`):**
  - Strips raw HTML into plain text in `jobs.description_plain`, drops `jobs.raw_json` & `startups.tech_stack_inferred`, filters test jobs, classifies `role_family`, and enforces strict domain ownership on ATS boards.

## Repository Structure

```text
├── scripts/
│   ├── discover_daily.py        # System 1: YC discovery + sequential sub-agents
│   └── refresh_due.py           # System 2: deterministic ATS sync + hash-gated refresh
├── src/
│   ├── tools/                   # Modular free-first data & search tools
│   │   ├── __init__.py          # Composes FreeToolkit & re-exports helpers
│   │   ├── base.py
│   │   ├── yc.py
│   │   ├── website.py
│   │   ├── search.py
│   │   ├── x_profile.py
│   │   ├── github.py
│   │   └── wikipedia.py
│   ├── prompts/                 # Separated sub-agent system prompts & schemas
│   │   ├── __init__.py
│   │   ├── startup_classifier.py
│   │   ├── ats_careers.py
│   │   └── founders_ceo.py
│   ├── agents.py                # Sub-agent orchestration & LiteLLM tool-call loop
│   ├── ats_engine.py            # ATS detection, domain proof & job normalization
│   ├── config.py                # Settings, RunTelemetry & LiteLLM Router pool
│   ├── guardrails.py            # Deterministic grounding, SSRF & coverage recovery
│   ├── models.py                # Pydantic strict JSON output schemas
│   ├── supabase_client.py       # PostgREST upsert/query & CSV exporter
│   └── free_tools.py            # Backward-compatible re-export shim
├── tests/
│   └── test_contracts.py        # Deterministic contract & guardrail tests
├── .github/workflows/
│   ├── 01_discover_daily.yml
│   └── 02_refresh_due.yml
└── supabase_v3_schema.sql
```

## GitHub Secrets / `.env` Keys

| Key | Required? | Purpose & Free Tier |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | **Recommended** | Google AI Studio (auto-discovers live Gemini Flash/Lite free models) |
| `OPENROUTER_API_KEY` | **Recommended** | OpenRouter (auto-discovers live `$0` tool-calling models + `openrouter/free`) |
| `TINYFISH_API_KEY` | **Recommended** | **12,000 Google searches/day + 1,000 Markdown fetches/day FREE** (`agent.tinyfish.ai`) |
| `SUPABASE_URL` & `SUPABASE_SERVICE_ROLE_KEY` | **For DB sync** | Supabase PostgREST (`--mode csv` works without DB keys) |
| `TAVILY_API_KEY`, `FIRECRAWL_API_KEY`, `JINA_API_KEY`, `SERPER_API_KEY`, `MONID_API_KEY`, `GITHUB_TOKEN` | Optional | Extra search/fetch/rate-limit boosters |

> **Database Setup:** Run `supabase_v3_schema.sql` in Supabase SQL Editor for a fresh setup, or run `ALTER TABLE public.github_action_runs ADD COLUMN IF NOT EXISTS run_report JSONB NOT NULL DEFAULT '{}'::jsonb;` on an existing v3 DB.

## Future Free LLM Providers (Expansion Reminder)

Currently this pipeline runs **only** Google AI Studio (`GEMINI_API_KEY`) and OpenRouter (`OPENROUTER_API_KEY`). If you want to add more `$0` providers later—**always use live `/models` auto-discovery (never hardcode model IDs because free model lists rotate frequently)**:

| Provider | Free Allowance | Key / Limits / Live Models URLs |
| :--- | :--- | :--- |
| **Groq** | ~30 RPM · 1,000 RPD · 8k TPM · 200k TPD (no card) | Keys: `https://console.groq.com/keys` · Limits: `https://console.groq.com/settings/limits` · Live models endpoint: `https://api.groq.com/openai/v1/models` |
| **Cloudflare Workers AI** | 10,000 Neurons/day free | Docs & Pricing: `https://developers.cloudflare.com/workers-ai/platform/pricing/` |
| **NVIDIA Build (NIM)** | Free trial tier (no card, OpenAI-compatible) | Keys: `https://build.nvidia.com/settings` · Base URL: `https://integrate.api.nvidia.com/v1` |

