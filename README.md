# Startup Jobs Intelligence v3 (Pydantic AI + `ats-scrapers`)

Lean, free-first startup, founder/CEO, and jobs intelligence pipeline:
- **System 1 (`scripts/discover_daily.py`):** Seeds from YC (`yc-oss` + YC `data-page`), runs 3 bounded **`Pydantic AI`** sub-agents (`StartupClassification`, `ATSCareersDecision` fallback, `FoundersOutput`), pulls live jobs via **`kalil0321/ats-scrapers`**, flags native website career pages (`careers_type='custom_website'`) without brittle HTML scraping, and queues ambiguous ATS matches (`50–89`) to `ats_review_queue`.
- **System 2 (`scripts/refresh_due.py`):**
  - `--jobs`: **0 LLM calls** — polls verified ATS boards every 12h, diffs `content_hash`, and applies grace-period closure (`missed_runs_count >= 2`).
  - `--stale`: **Hash-gated** — only calls LLM if homepage/YC `content_hash` changed or `current_ceo` is missing.

## GitHub Secrets / `.env` Keys

| Key | Required? | Purpose & Free Tier |
| :--- | :--- | :--- |
| `GEMINI_API_KEY` | **Recommended (1 of 2 AI keys)** | Primary LLM via Google AI Studio (`gemini-2.5-flash`, ~1,500 RPD free, no card) |
| `OPENROUTER_API_KEY` | **Alternative / Fallback** | OpenRouter `:free` models (`google/gemini-2.5-flash-lite:free`, 50 RPD free) |
| `SUPABASE_URL` & `SUPABASE_SERVICE_ROLE_KEY` | **Only for Supabase mode** | Needed for `--mode supabase` / `both` and `refresh_due.py` (`--mode csv` needs 0 DB keys) |
| `TINYFISH_API_KEY` | Optional (free) | TinySearch (500/hr) + TinyFetch (1,000 URLs/day) forever free |
| `MONID_API_KEY` | Optional (free) | `/free/linkedin/search` ($0) + $1 signup credit |
| `CONTEXT_DEV_API_KEY` | Optional (free) | 1,000 credits/month (company + people search) |
| `TAVILY_API_KEY` | Optional (free) | 1,000 searches/month |
| `FIRECRAWL_API_KEY` | Optional (free) | 1,000 scrapes/month |
| `JINA_API_KEY` | Optional | Keyless works at 20 RPM; key unlocks 500 RPM + 10M free tokens |
| `SERPER_API_KEY` | Optional | 2,500 one-time free Google queries (last-resort dork fallback) |
| `GITHUB_TOKEN` | Auto in GitHub Actions | Raises GitHub org lookup limit from 60/hr to 5,000/hr |

*Zero-key built-ins that always run automatically:* `yc-oss`, YC `data-page`, `kalil0321/ats-scrapers`, local `curl_cffi`/`selectolax`/`trafilatura`/`extruct`, `Wikipedia REST`, `Jina Reader` (keyless), and `Veezee` (auto-minted 200 cr/day per IP).

## Quick Start

```bash
pip install -r requirements.txt
cp .env.example .env

# Local CSV test on 5 startups (works even with 0 keys!)
python scripts/discover_daily.py --slugs posthog,supabase,resend,vanta,stripe --mode csv

# Local or GitHub Actions run for 20 new YC startups -> Supabase + CSV
python scripts/discover_daily.py --limit 20 --mode both
```

Run `supabase_v3_schema.sql` once in your Supabase SQL Editor before using `--mode supabase` or `02_refresh_due.yml`.
