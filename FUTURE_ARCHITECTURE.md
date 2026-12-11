# Future Architecture & Phase 2 Scale Roadmap

This document records the next-stage architecture upgrades to adopt once daily startup/job volume outgrows stateless GitHub Actions crons.

## 1. Compute Migration: GitHub Actions Trigger + Hugging Face Spaces Worker
- **Keep GitHub Actions** as the free lightweight cron scheduler & secrets trigger while daily discovery stays under ~500 new startups/day and job refresh stays under ~2,000 ATS boards/run.
- **When to move to Hugging Face Spaces (Free CPU Basic: 2 vCPU, 16 GB RAM, 50 GB disk)**:
  - Run a persistent Python worker / FastAPI trigger endpoint inside an HF Space (`Dockerfile` + `uvicorn` + `scripts/`).
  - Have GitHub Actions cron send an authenticated `POST /run-discover` or `POST /run-refresh` wake-up request so the Space never stays asleep past the 48-hour inactivity window.
  - Keep all durable state in Supabase Postgres (never rely on ephemeral HF container disk).
- **Why not Cloudflare Workers**: Free Cloudflare Workers cap CPU execution time and memory (`128 MB`) and cannot run native Python scraping dependencies (`curl_cffi`, `selectolax`, `trafilatura`, `litellm`, `ats-scrapers`).

## 2. Durable Job Queue: PostgreSQL `FOR UPDATE SKIP LOCKED` / `pg-boss` / `DBOS`
- Create a `work_items (id, kind, entity_key, status, attempts, next_retry_at, locked_by, lock_expires_at, last_error)` table inside the existing Supabase PostgreSQL database (zero new queue infrastructure).
- Worker loop claims batches with `SELECT ... FOR UPDATE SKIP LOCKED`, processes 1 startup per isolated unit with exponential backoff on transient failures, and moves permanent failures ("poison pills") out of the main queue after `max_attempts`.
- Prevents duplicate processing across concurrent workers and survives mid-run crashes cleanly.

## 3. LLM Observability & Evaluation: Langfuse + Golden CI
- **Langfuse (self-hosted or free cloud tier)**: Emit one trace per startup with child spans per sub-agent turn (`model`, `prompt_version`, `tokens`, `latency_ms`, `repair_triggered`, `guardrail_drops`) so you can measure which free models hallucinate most often.
- **Per-field quality metrics**: Track `quality_summary` JSONB metrics (`% funding verified`, `% founders with LinkedIn`, `% custom_website downgraded`, `% jobs role_family=other`) and trigger alerts if any metric drops sharply.
- **Offline Golden Eval + VCR Replay**: Record real HTTP responses for 50–100 hand-labeled YC startups (`pytest-recording` / `respx`) and run CI regression evals on every prompt or guardrail change.

## 4. Optional Phase 2 Tooling From GitHub Trending
- **`weave-os/router` (Optional Multi-Provider Router)**: Lightweight Go proxy + HMM classifier sidecar routing Anthropic/OpenAI/Gemini/OpenRouter prompts in `<50ms` with OpenTelemetry spans — optional future upgrade if we outgrow LiteLLM's `free-pool` router.
- **`mksglu/context-mode` Pattern (Tool-Output Indexing)**: Index large scraped pages/logs locally (e.g., SQLite FTS5) and return only targeted snippets to the LLM context window to cut prompt tokens and improve accuracy on free models.
- **`D4Vinci/Scrapling` (Stealth Scraping Backup)**: Stealth HTTP + Cloudflare Turnstile bypass + adaptive CSS/Markdown extraction as an optional free upgrade for `bot_blocked` sites.

## 5. Dead-Man's Switch & Watchdog Alerts
- Add a Healthchecks.io ping at the end of `01_discover_daily.yml` and `02_refresh_due.yml` to alert immediately if GitHub disables a scheduled workflow or a run crashes silently.
- Add a scheduled SQL watchdog (`00_watchdog.yml`) checking for zombie `status='running'` rows older than 45 minutes, `llm_failed / total > 20%`, or sudden mass job closures.
