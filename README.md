# Startup Jobs Intelligence v4.0 (Modular Tools, Guardrails, Notion Run Reports & Telegram Alerts)

Lean, free-first startup, founder/CEO, and jobs intelligence pipeline:
- **Unified `litellm.Router` Pool (`src/config.py`):** Queries Google AI Studio (`/v1beta/models`) and OpenRouter (`/api/v1/models?supported_parameters=tools`) live at startup for `$0` models, combines both providers inside `free-pool` with per-model RPM/TPM budgets (`usage-based-routing-v2` + `enable_pre_call_checks=True`), `allowed_fails=2` + `cooldown_time=25s`, and `openrouter/free` as overflow.
- **System 1 (`scripts/discover_daily.py`, `06:00 UTC`):** Processes YC companies sequentially (`Semaphore(1)`), extracts company profiles, founders, bio-link expanded social links (Linktree/Carrd/Bento/TikTok/YouTube), verified non-expiring avatars, ATS boards, and open jobs.
- **System 2 (`scripts/refresh_due.py`, `18:00 UTC`):** Zero-LLM ATS job board sync (`--jobs-limit 400`) + hash-gated stale startup/founder refresh (`--stale`), with safe 3-run/4-run `suspected_closed` -> `closed` transitions.
- **Notion Run Reports + Telegram Alerts (`src/notifications.py`):**
  - Publishes a structured **A–F Run Report** to Notion (`NOTION_DATABASE_ID` `Pipeline Runs` database or `NOTION_PARENT_PAGE_ID`) with status hero, errors/warnings, pipeline counts, LLM token & model breakdown, tools/APIs health toggle, and per-startup execution trace.
  - Sends a compact **Telegram HTML alert** on every System 1 & System 2 run with a direct clickable link to that run's **Notion Report** page (`📄 Notion Report`) + GitHub Run link.
- **Modular Free Tools (`src/tools/`) & Guardrails (`src/guardrails/`):**
  - Keyless Context.dev endpoints (`r.context.dev` / `s.context.dev`, 1 immediate retry on `429`), `yc-oss`, YC `data-page`, `selectolax` / `trafilatura` / `extruct`, `hn.algolia.com`, `mdfromx` / `xcrap`, GitHub org/user, Wikipedia, and bio-link expansion.
  - Modularized guardrails (`startup.py`, `founders.py`, `ats.py`, `hashing.py`, `urls.py`) enforcing SSRF protection, zero invented funding/emails/founders, and domain-verified ATS ownership.

## Repository Structure

```text
├── scripts/
│   ├── discover_daily.py        # System 1: YC discovery + sequential sub-agents
│   └── refresh_due.py           # System 2: deterministic ATS sync + hash-gated refresh
├── src/
│   ├── tools/                   # Modular free-first data & search tools
│   ├── prompts/                 # Separated sub-agent system prompts & schemas
│   ├── guardrails/              # Modular grounding, SSRF, hashing & ATS proof
│   ├── agents.py                # Sub-agent orchestration & LiteLLM tool-call loop
│   ├── ats_engine.py            # ATS detection, domain proof & job normalization
│   ├── config.py                # Settings, RunTelemetry & LiteLLM Router pool
│   ├── models.py                # Pydantic strict JSON output schemas
│   ├── notifications.py         # Notion Run Report publisher + Telegram alert link
│   └── supabase_client.py       # Supabase PostgREST client
├── tests/
│   └── test_contracts.py        # Deterministic contract, Notion & Telegram tests
├── .github/workflows/
│   ├── 01_discover_daily.yml    # Daily 06:00 UTC
│   └── 02_refresh_due.yml       # Daily 18:00 UTC (--jobs --jobs-limit 400 --stale)
├── FUTURE_ARCHITECTURE.md       # Phase 2 scaling & orchestration roadmap
└── supabase_v4_schema.sql       # Supabase PostgreSQL schema (backward-compatible with v3)
```

## GitHub Secrets / `.env` Keys

| Key | Required? | Purpose |
| :--- | :--- | :--- |
| `SUPABASE_URL` & `SUPABASE_SERVICE_ROLE_KEY` | **Required** | Supabase PostgREST database storage |
| `GEMINI_API_KEY` & `OPENROUTER_API_KEY` | **Recommended** | Free multi-provider LLM router pool |
| `NOTION_API_KEY` | **Recommended** | Notion internal integration token (`ntn_...`) for Run Reports |
| `NOTION_DATABASE_ID` | **Recommended** | Notion `Pipeline Runs` database ID (`433a3685-8a94-8120-9422-da0d4f727fd7`) |
| `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` | **Recommended** | Post-run summary alert linking directly to each Notion Report |
| `TINYFISH_API_KEY`, `TAVILY_API_KEY`, `FIRECRAWL_API_KEY`, `JINA_API_KEY`, `SERPER_API_KEY`, `MONID_API_KEY`, `GITHUB_TOKEN` | Optional | Extra search/fetch/rate-limit boosters |

> **Database Setup:** Run `supabase_v4_schema.sql` in Supabase SQL Editor for a fresh setup (fully compatible with existing v3 tables).
