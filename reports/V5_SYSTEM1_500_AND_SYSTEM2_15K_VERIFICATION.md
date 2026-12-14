# V5 System 1 (500 Cold) & System 2 (1-Month / 15,000-Company) Verification Report

**Date:** 2026-12-14  
**Version:** `v5.4`  
**Workspace:** `/home/user/startup-jobs-v5-exp/` (`/home/user/startup-jobs-v4/` untouched)

---

## 1. Fixes Applied
1. **Removed `context.dev` Dependency (`sources/web_fetcher.py`, `sources/search_corroborator.py`):**
   - Page fetch cascade now uses fast local `static_html` (`12s` homepage, `8s` secondary probes) -> **`TINYFISH_API_KEY`** (`https://api.fetch.tinyfish.ai`) -> **`JINA_API_KEY`** -> **`FIRECRAWL_API_KEY`**.
   - Search waterfall now routes **`TINYFISH_API_KEY`** (`12,000/day` free) -> **`TAVILY_API_KEY`** -> **`SERPER_API_KEY`** -> polite **`Exa MCP`** fallback.
2. **Fixed Two Data-Quality Edge Cases (`quality/quality_gate.py`):**
   - **Same-Root Subdomain Redirects Allowed:** `mystery.org -> about.mystery.org` no longer triggers false `cross_domain_redirect` quarantine while genuine external redirects (`-> bigbuyer.com`) remain quarantined.
   - **Outbound Native ATS Ownership Guard (`unverified_outbound_ats_link`):** Native careers links pointing to external third-party ATS boards (e.g., an acquired company linking to its buyer's Greenhouse/Ashby board) are verified against company name/domain/former names and rejected cleanly if mismatched.
3. **Flexible Free Log Archival (`archive/audit_archiver.py`, `archive/telegram_reviewer.py`):**
   - `R2Uploader` now supports **Cloudflare R2**, **Backblaze B2** (`B2_ENDPOINT_URL`, `B2_KEY_ID`, `B2_APPLICATION_KEY`, `B2_BUCKET` with automatic region inference), and generic S3v4.
   - Added `create_daily_archive_zip()` + `TelegramReviewer.send_daily_archive_zip()` to bundle a full day's quarantine/rejection JSONs into one compact `.zip` (`~255 KB` for `150` companies/day; `3.45 MB` verified for `1,999` files).
4. **Built & Upgraded V5 System 2 (`scripts/refresh_due_v5.py` + `quality/staging_store.py`):**
   - **Tier 1 (`ats_daily`):** Direct JSON board refreshes (`Ashby`, `Greenhouse`, `Lever`, `Rippling`, `Dover`, `Workable`, `Gem`, `WaaS`) with `plan_job_transitions()` outage freeze (`fetch_ok=False` -> `0` jobs deleted) and `3–4` miss closure protection.
   - **Tier 2 (`native_stale`):** 14-day hash-gated refresh using V5 Quality Gate + `safe_merge_production_record()` (never overwrites verified data if site transiently fails).
   - **Tier 3 (`quarantine_retry`):** Exponential backoff (`7d -> 14d -> 30d -> parked_dead`) that automatically promotes recovered companies back to `companies`.
   - **Tier 4 (`parked_dead`):** Dead `Inactive`/`Acquired` & missing-domain records are parked (`0` wasted crawls in System 2).
   - **30-Day Log Pruning (`prune_old_logs`):** Safely prunes `review_cases` & `validation_history` older than 30 days once archived externally, keeping Supabase Project #1 bounded indefinitely.

---

## 2. V5 System 1 Live Verification: `500` Brand-New Cold Uncached Startups (`offset=2000..2500`)
- **Report:** `reports/stress_test/sys1_500_cold_v54.json` | **DB:** `data/stress_sys1_500_cold_v54.sqlite`
- **Duration & Throughput:** **`173.85s` (`2.90 minutes`)** at **`172.56 companies/min`** (`P50 = 1,808.75 ms`, `P95 = 8,970.52 ms`, `330.59 MB` peak RSS, `2,069.42 ms` SQLite write).
- **Decisions:** `APPROVED = 371 (74.2%)`, `QUARANTINED = 109 (21.8%)`, `REJECTED = 20 (4.0%)`.
- **Jobs Published:** **`833`** (`Ashby: 334`, `WaaS: 285`, `Native: 111`, `Greenhouse: 78`, `Rippling: 12`, `Lever: 11`, `Workable: 1`, `Dover: 1`), `22` salaried, `99` duplicate jobs blocked.
- **Data-Quality Verification:**
  - `duplicate_company_domains = 0`, `duplicate_company_job_titles = 0`, `s3_signed_avatar_leaks = 0`, `processing_failures = 0`, `context_dev_requests = 0`.
  - **Live Catch Verified:** `lyrebird.ai` had `12` outbound links pointing to Descript's external ATS board — all `12` were caught and blocked by the new `unverified_outbound_ats_link` guard.
  - **Archive:** `129 / 129 (100%)` archived (`0` failures).

---

## 3. V5 System 2 Live 1-Month / `15,000`-Company Growth Benchmark
- **Report:** `reports/system2/system2_1month_15k_benchmark.json` | **DB:** `data/system2_1month_15k.sqlite`
- **Simulated 30-Day Scale (`500/day × 30`):** `10,500` approved companies (`1,186` `ats_daily`, `9,320` `native_stale`), `4,500` quarantined/rejected (`3,203` `parked_dead`, `1,297` `quarantine_retry`), `10,505` jobs, `15,220` founders, `30,000` `review_cases`, `15,000` `validation_history`.
- **Live Refresh Performance on the `15,000`-Company DB:**
  - Indexed due-query selection across 15,000 rows: **`3.74 ms`**
  - Tier 1 ATS refresh (`157` live boards): **`157/157` OK**, `1,686` jobs opened, `440` updated, `0` frozen/errors
  - Tier 2 Native stale refresh (`50` live sites): **`50/50` OK**, `0` errors
  - Tier 3 Quarantine retry (`30` live sites): **`6` recovered to `APPROVED`** (including subdomain-redirect fix), **`24` backoff-rescheduled**, `0` errors
  - 28-day log pruning executed cleanly (`2,000` `review_cases` + `1,000` `validation_history` pruned)
  - Total System 2 runtime: **`23.04 seconds`**, `175.42 MB` peak RSS, **`72.62 MB`** total SQLite footprint (`<15%` of Supabase's `500 MB` free tier).

---

## 4. Full Automated Test Verification
- `pytest -v /home/user/startup-jobs-v5-exp/tests/`: **`46 / 46 PASSED` in `8.06s`** (including `test_system2_refresh.py`, `test_archive_integrity.py`, `test_failure_recovery.py`, `test_quality_gate_and_v5.py`, `test_v4_regressions.py`).
- `python3 /home/user/startup-jobs-v5-exp/scripts/archive_audit.py`: **`1,999 / 1,999` (`100%`) valid**, `0` invalid files.
