# Startup Jobs Intelligence v3.1 (Pydantic AI FallbackModel + Live Daily Registry + `ats-scrapers`)

Lean, free-first startup, founder/CEO, and jobs intelligence pipeline:
- **Dynamic Daily Model Discovery + `FallbackModel` (`src/config.py`):** Queries Google AI Studio (`/v1beta/models`) and OpenRouter (`/api/v1/models?supported_parameters=tools`) live on startup for $0 non-deprecated models, chaining them into Pydantic AI's native `FallbackModel` (`ToolOutput` compatible) — never breaks on stale hardcoded model strings.
- **System 1 (`scripts/discover_daily.py`):** Seeds active/hiring newest YC startups (`--sort hiring_newest`), runs 3 structured-prompt **`Pydantic AI`** sub-agents, pulls live ATS jobs via **`kalil0321/ats-scrapers`** with strict domain proof (`>=95` verified, `50–89` -> `ats_review_queue`), and detects native site career pages (`careers_type='custom_website'`).
- **System 2 (`scripts/refresh_due.py`):**
  - `--jobs`: **0 LLM calls** — polls verified ATS boards every 12h, diffs `content_hash`, and closes missing jobs after 2 missed runs.
  - `--stale`: **Hash-gated** — only calls LLM if homepage/YC `content_hash` changed or `current_ceo` is missing.

## GitHub Secrets / `.env` Keys

| Key | Required? | Purpose & Free Tier |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | **Recommended** | Google AI Studio (auto-selects live `gemini-3.5-flash-lite` / `3.8-flash`) |
| `OPENROUTER_API_KEY` | **Recommended** | OpenRouter (auto-selects live `$0` tool-calling models + `openrouter/free`) |
| `SUPABASE_URL` & `SUPABASE_SERVICE_ROLE_KEY` | **For DB sync** | Supabase PostgREST (`--mode csv` works without DB keys) |
| `TINYFISH_API_KEY`, `MONID_API_KEY`, `CONTEXT_DEV_API_KEY`, `TAVILY_API_KEY`, `FIRECRAWL_API_KEY`, `JINA_API_KEY`, `SERPER_API_KEY` | Optional free boosters | Web search, LinkedIn/people enrichment, Markdown scraping |
