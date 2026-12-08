# Startup Jobs Intelligence v3.2 (Unified Socials, Open-Source Detection, LinkedIn Hydration & Provenance)

Lean, free-first startup, founder/CEO, and jobs intelligence pipeline for AI search, AEO/SEO, and job matching:
- **Dynamic Daily Model Discovery + `FallbackModel` (`src/config.py`):** Queries Google AI Studio (`/v1beta/models`) and OpenRouter (`/api/v1/models?supported_parameters=tools`) live on startup for `$0` non-deprecated models, chaining them into Pydantic AI's native `FallbackModel` (`ToolOutput` compatible).
- **System 1 (`scripts/discover_daily.py`):**
  - Seeds YC startups (`--sort hiring_newest` by default, plus optional `--hiring-only` filter to test/ingest only actively hiring startups).
  - Runs 3 structured-prompt **`Pydantic AI`** sub-agents with unified `social_links` JSONB (domain-verified, no status tweets or nav collisions), `is_open_source` + `github_url` + `github_stars`, SEO/AEO fields (`use_cases`, `pricing_model`, `total_raised_usd`, non-empty `description` fallback), and `data_sources` + `last_verified_at`.
  - Hydrates founder LinkedIn profiles (`avatar_url`, `headline`, `location`, `past_companies`, `education`, `is_repeat_founder`, unified `social_links`) via `Context.dev` + `Veezee`.
  - Pulls live ATS jobs via **`kalil0321/ats-scrapers`** with strict domain proof (`>=95` verified, `50–89` -> `ats_review_queue`), supports explicit `unknown` status when data is missing, and detects native site career pages (`careers_type='custom_website'`).
- **System 2 (`scripts/refresh_due.py`):**
  - `--jobs`: **0 LLM calls** — polls verified ATS boards every 12h, diffs `content_hash`, updates `last_verified_at`/`data_sources`, and closes missing jobs after 2 missed runs.
  - `--stale`: **Hash-gated** — only calls LLM if homepage/YC `content_hash` changed or `current_ceo` is missing.

## GitHub Secrets / `.env` Keys

| Key | Required? | Purpose & Free Tier |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | **Recommended** | Google AI Studio (auto-selects live `gemini-3.5-flash-lite` / `3.8-flash`) |
| `OPENROUTER_API_KEY` | **Recommended** | OpenRouter (auto-selects live `$0` tool-calling models + `openrouter/free`) |
| `SUPABASE_URL` & `SUPABASE_SERVICE_ROLE_KEY` | **For DB sync** | Supabase PostgREST (`--mode csv` works without DB keys) |
| `CONTEXT_DEV_API_KEY` | **Recommended** | LinkedIn founder profile hydration (`avatar_url`, `past_companies`, `education`, `1,000` credits/mo free) |
| `TINYFISH_API_KEY`, `MONID_API_KEY`, `TAVILY_API_KEY`, `FIRECRAWL_API_KEY`, `JINA_API_KEY`, `SERPER_API_KEY` | Optional free boosters | Web search, LinkedIn/people enrichment, Markdown scraping |

> **Database Setup:** Run `supabase_v3_schema.sql` in your Supabase SQL Editor before running v3.2 (it drops and recreates the clean v3.2 tables with unified `social_links` JSONB, `is_open_source`, `last_verified_at`, `data_sources`, and `unknown` statuses).
