# Startup Jobs Intelligence v3.3 (Direct LiteLLM Router, Free X/Search/Markdown APIs, Clean Data & Visible Telemetry)

Lean, free-first startup, founder/CEO, and jobs intelligence pipeline:
- **Direct `litellm.Router` (`src/config.py`):** Queries Google AI Studio (`/v1beta/models`) and OpenRouter (`/api/v1/models?supported_parameters=tools`) live on startup for `$0` models, wiring RPM caps, `allowed_fails=1` + `cooldown_time=120s`, and automatic cross-provider fallbacks.
- **Visible Error Telemetry (`github_action_runs`):** Never hides LLM or tool errors behind a fake `"success"` status — records `status` (`success | partial_failure | failed`) and full error summaries in `github_action_runs.notes`.
- **Free Zero-Burn Data Stack (`src/free_tools.py`):**
  - **TinySearch & TinyFetch** (`api.search.tinyfish.ai` / `api.fetch.tinyfish.ai` with `X-API-Key` — **12,000 searches/day + 1,000 JS Markdown fetches/day FREE**), plus `ddgs` and keyless Jina Reader (`r.jina.ai`).
  - **Zero-Key X Profiles:** **`mdfromx.com`** (primary) + **`xcrap.cc`** (fallback) for permanent `pbs.twimg.com` `avatar_url`, bio, location, website/LinkedIn links, and recent posts.
  - **GitHub Public API:** Extracts public founder emails, portfolios, avatars, and top repository licenses/stars (distinguishing true core-product open-source vs companies that only host SDKs).
  - *Note:* `Context.dev` credit-burning endpoints are removed so no monthly credits are wasted.
- **Clean Jobs & Anti-Collision ATS Engine (`src/ats_engine.py`):**
  - Strips all raw HTML into clean plain text in `jobs.description_plain`, drops `jobs.raw_json` & `startups.tech_stack_inferred`, filters `"TEST"` jobs, fixes `role_family` (`product` / `engineering` / `sales_gtm` / `marketing`), and prevents brand-name ATS collisions (e.g. `tryrender.ai` vs `render.com`).

## GitHub Secrets / `.env` Keys

| Key | Required? | Purpose & Free Tier |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | **Recommended** | Google AI Studio (auto-discovers live Gemini Flash/Lite free models) |
| `OPENROUTER_API_KEY` | **Recommended** | OpenRouter (auto-discovers live `$0` tool-calling models + `openrouter/free`) |
| `TINYFISH_API_KEY` | **Recommended** | **12,000 Google searches/day + 1,000 Markdown fetches/day FREE** (`agent.tinyfish.ai`) |
| `SUPABASE_URL` & `SUPABASE_SERVICE_ROLE_KEY` | **For DB sync** | Supabase PostgREST (`--mode csv` works without DB keys) |
| `TAVILY_API_KEY`, `FIRECRAWL_API_KEY`, `JINA_API_KEY`, `SERPER_API_KEY`, `MONID_API_KEY`, `GITHUB_TOKEN` | Optional | Extra search/fetch/rate-limit boosters |

> **Database Setup:** Run the updated `supabase_v3_schema.sql` in Supabase SQL Editor before running v3.3 (drops `jobs.raw_json` and `startups.tech_stack_inferred` cleanly).
