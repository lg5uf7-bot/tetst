# Startup Jobs Intelligence — Master Evolution, Architecture, Benchmarks & Roadmap (`v0` → `v5.4`)

**Last Updated:** 2026-12-14  
**Production Release:** `v5.4` (System 1 + System 2 + Cloudflare R2 Audit Archive + Telegram Anti-Flooding Review)  
**Target Daily Scale:** `500` companies/day (`~15,000` company evaluations/month) on `$0–$2/mo` stack

---

## 1. Complete Version Evolution (`v0` → `v5.4`)

### Phase 0–2 (`v0` – `v2`): Initial Scraping & Early Prototypes
- **Goal:** Pull Y Combinator startups, detect open roles, and extract founder/funding details into Supabase.
- **What broke:** Ad-hoc scraping mixed LLM guesses with raw HTML, allowed silent overwrites of verified records, lacked ATS board ownership verification, and mixed expired S3 avatar URLs or noisy CTA links (`"Apply Now"`, `"Learn More"`) into job listings.

### Phase 3 (`v3`): Structured Pipeline + Notion & Linear Tracking
- **Built:** `/home/user/startup-jobs-v3/` (`100 KB` zip), wired Linear (`Lhj123`), created the Notion Knowledge Hub (`433a3685-8a94-8123-a960-e4fea22879bb`) and Notion `Pipeline Runs` database (`433a3685-8a94-8120-9422-da0d4f727fd7`).
- **Limitation:** Heavy LLM dependency for extraction, limited deterministic ATS coverage, and no field-level quarantine isolation.

### Phase 4 (`v4`): Multi-Agent + FreeToolkit + System 1 & System 2 Split
- **Built:** `/home/user/startup-jobs-v4/` (`13/13` passing tests), introducing:
  - **System 1 (`01_discover_daily.yml`):** Daily discovery + `FreeToolkit` (`TinySearch` 12k/day + `TinyFish Fetch` 1k/day + `Tavily`/`Serper`/`Jina`/`DDGS`).
  - **System 2 (`02_refresh_due.yml`):** Zero-LLM job refreshes with `plan_job_transitions()` outage freeze and `3–4` missed-run closure protection.
  - **Observability:** Telegram summary alerts + Notion Run Reports.
- **Production Audit Findings (`supabase_audit_2026_12_12.json`, 99 rows from run `48890869024`):**
  1. **Expiring S3 Signed Avatars:** YC Bookface S3 URLs containing `X-Amz-Signature` expired within hours.
  2. **ATS Ownership Collisions:** Third-party/marquee ATS links (`lever.co/google`, buyer ATS boards on acquired startups) were attached to the wrong company.
  3. **Salary & Native Job Noise:** Backward HTML slicing bled neighboring salaries onto wrong roles; hourly contractor rates or marketing CTAs leaked as full-time jobs.
  4. **Silent Overwrites & No Quarantine Isolation:** Re-runs could degrade verified funding/logos with weaker aggregator guesses, and failed/blocked companies lacked structured quarantine + full diagnostic audit logs.
  5. **LLM Bottlenecks:** Relying on LLM agents for every startup slowed runs and risked malformed JSON / hallucinated LinkedIn URLs.

### Phase 5.0 (`v5.0`): Deterministic-First Core & Extraction Hardening
- **Built:** `/home/user/startup-jobs-v5/` (`59 KB` zip) + `/home/user/startup-jobs-v5-exp/` workspace.
- **Key Architectural Shift:**
  - Replaced per-company LLM loops with deterministic extractors (`extractors/deterministic.py`) + direct JSON ATS APIs (`Ashby`, `Greenhouse`, `Lever`, `Rippling`, `Dover`, `Workable`, `Gem`, `WaaS`), reserving hosted LLM fallback strictly for the **`~8.4%`** of startups with opaque JS/native pages (`91.6%` resolved deterministically at `$0`).
  - Enforced `verify_ats_ownership()`, `is_valid_careers_page()`, `sanitize_avatar_url()` (`0` S3 signed leaks), and `find_role_salary()` precision guards.
  - Validated `100` (`14/14`) and `200` (`82/82`) unseen startup precision + `11/11` `test_v5_suite.py` + `14/14` `test_v4_regressions.py`.

### Phase 5.1 – 5.2 (`v5.1` – `v5.2`): Quality Gate, Separate Dataset A/B Validation & Weekly Loop
- **Built:** `quality/quality_gate.py` (8-dimension scoring + `APPROVED` / `QUARANTINED` / `REJECTED`), `quality/staging_store.py`, `sql/v5_quality_quarantine_schema.sql`, `scripts/weekly_review.py`.
- **Golden Rules Enforced:**
  - **Never combine Dataset A (50 random YC) and Dataset B (50 difficult YC)** into one blended score.
  - **Missing != Invalid:** Missing salary, funding, or zero open jobs cleanly abstain (`MISSING`) rather than failing validation.
  - **Monotonic Protection (`safe_merge_production_record`):** Never overwrite verified fields with weaker/contradictory scrapes.
- **4 Root Causes Caught & Fixed Between `v5.1` and `v5.2`:**
  1. `signals["ats_candidates"]` vs `ats_links` key mismatch (recovered `caddy` & `wafer`).
  2. HTTP `403` bot-blocked & `Acquired` unreachable domains demoted cleanly from `companies` -> `quarantined_companies` (`6` companies demoted cleanly).
  3. `/jobs/<uuid>/apply` native links (`tryprism.com`) supported cleanly.
  4. Cross-provider duplicate retirement (`waas:*` -> `ashby:*`) eliminated `33` duplicate job titles (`0` duplicates remaining).

### Phase 5.3 (`v5.3`): Production-Scale Stress Testing (`50 -> 2,000`), Audit Archival & 20 Failure Tests
- **Built:** `archive/audit_archiver.py` (27-field JSON Schema + canonical SHA-256 + atomic `fsync`/`os.replace` + secret/PII scrubbing + Cloudflare R2 S3v4 + retry queue), `archive/telegram_reviewer.py` (anti-flooding priority + grouped digest + summary + retry queue), `scripts/stress_test.py`, `scripts/daily_report.py` + 5 Matplotlib charts, `tests/test_archive_integrity.py`, `tests/test_failure_recovery.py` (20 scenarios).
- **Bugs Caught & Fixed During Stress Testing:**
  1. `sources/web_fetcher.py`: Stopped escalating `HTTP 404` & dead-DNS (`code=0`) probes to `context.dev`, raising throughput **4–6×** (`39/min` -> `170–269/min`).
  2. `archive/audit_archiver.py`: Fixed `R2Uploader.put_and_verify()` readback checksum check (wire-byte SHA-256 + canonical `verify_archive_payload()`).
  3. `archive/telegram_reviewer.py`: Added `process_retry_queue()` replay.

### Phase 5.4 (`v5.4` — Current GitHub-Ready Release): Zero `context.dev`, `TinyFish` Routing, Quality Edge-Case Fixes & System 2 (`15,000`-Company Scale)
- **What Changed in `v5.4`:**
  1. **Removed `context.dev` dependency** (exhausted quota): `static_html` (`12s`/`8s`) -> `TINYFISH_API_KEY` -> `JINA_API_KEY` -> `FIRECRAWL_API_KEY`.
  2. **Wired `TINYFISH_API_KEY` (`12k/day` search + `1k/day` fetch) -> `TAVILY_API_KEY` -> `SERPER_API_KEY` -> `Exa MCP` fallback** in `sources/search_corroborator.py`.
  3. **Same-Root Subdomain Redirects Allowed (`quality_gate.py`):** `mystery.org -> about.mystery.org` is approved; true external redirects remain quarantined.
  4. **Outbound Native ATS Ownership Guard (`unverified_outbound_ats_link`):** Caught `12` third-party/buyer ATS links on `lyrebird.ai` during live `500`-company testing.
  5. **Cloudflare R2 + Backblaze B2 + Daily Zip Bundle (`create_daily_archive_zip`):** Supports individual JSON upload to Cloudflare R2 (`0.23 GB/yr` at `500/day`, `2.3%` of R2's `10 GB` free tier, `$0` egress) plus optional 1-file daily `.zip` (`~255 KB/day`).
  6. **Upgraded V5 System 2 (`scripts/refresh_due_v5.py`):** 4-tier scheduler (`ats_daily`, `native_stale`, `quarantine_retry` exponential backoff, `parked_dead`), `plan_job_transitions()` outage freeze, `safe_merge` protection, and `30-day` log pruning (`prune_old_logs`).
  7. **Bug Caught & Fixed During `15k` System 2 Test:** Fixed `is_valid_careers_page()` 4-argument call signature in `_fetch_tier2_or_3_site` (`0` errors on all 80 live site checks).

---

## 2. Dead Ends & Rejected Approaches (Do Not Revisit)
- **Unviable Keyless APIs:** Brave Search API, GitHub Models (retired), Mistral (`402`), Cerebras, Web2MD (`3/day`), Clearbit Logo API, OpenCorporates anonymous (`401`), Reddit `.json` (`403`), `45bwzj1sgc-dsn.algolia.net` (`403`), `jobs.dover.com/.well-known/search` (`429`), Dover `/api/v1/external/*` (`403`), `pollinations.ai` (`401/402/429`), `api.llm7.io` (`401`), `context.dev` (quota exhausted).
- **Small Local GGUF Models:** `qwen3-0.6b`, `qwen2.5-0.5b`, `SmolLM2-1.7B`, `Llama-3.2-1B` failed structured JSON extraction and binary `"CURRENT"|"DEPARTED"` founder verification.
- **Keyless Exa MCP Alone at Scale:** Hits `56.5%` `429` at `50` companies, `78.4%` at `100`, and `90.6%` at `250`. Use `TINYFISH_API_KEY` / `TAVILY_API_KEY` / `SERPER_API_KEY` first.
- **Dropbox / MEGA / Linkbox / Telebox for Logs:** Dropbox has `2 GB` free + 4-hour OAuth token expiry; MEGA lacks clean REST S3 `PUT`; Linkbox/Telebox lack stable developer APIs. **Cloudflare R2** (`10 GB` free, `$0` egress, official S3 API) is strictly superior.

---

## 3. Verified Benchmark & Quality Results

### A. Independent Dataset A vs Dataset B (`v5.2`, Never Combined)
| Metric | Dataset A (50 Random YC) | Dataset B (50 Difficult YC) |
| :--- | ---: | ---: |
| Approved / Quarantined / Rejected | `37 / 12 / 1` (`74.0%` / `24.0%` / `2.0%`) | `42 / 6 / 2` (`84.0%` / `12.0%` / `4.0%`) |
| Mean Quality Score | `88.69` | `89.53` |
| Bad Identity Caught | `12 / 12` (`100.0%`) | `6 / 6` (`100.0%`) |
| Hiring Precision / Recall | `100.0%` / `85.71%` (`TP=12, FP=0, FN=2`) | `100.0%` / `94.12%` (`TP=32, FP=0, FN=2`) |
| Duplicate Jobs / S3 Leaks | `0` / `0` | `0` / `0` |

### B. Progressive Scale (`50 -> 2,000`) & Cold `500` System 1 (`v5.4`)
- `50 -> 2,000` scale waves (`reports/stress_test/stress_test_summary.json`): `2,000` real YC startups processed in **`446.05s` (`269.03/min`)**, `1,400` approved, `600` archived (`100%`), `3,285` jobs, `373.5 MB` peak RSS, `0` crashes, `0` duplicate domains/jobs.
- **`v5.4` Cold `500` System 1 (`offset=2000..2500`, `reports/stress_test/sys1_500_cold_v54.json`):** **`173.85s` (`2.90 min`, `172.56/min`)**, `APPROVED=371, QUARANTINED=109, REJECTED=20`, **`833` published jobs**, `129/129` archived, **`12` outbound ATS leaks caught on `lyrebird.ai`**, `0` failures.

### C. System 2 at 1-Month / `15,000`-Company Scale (`reports/system2/system2_1month_15k_benchmark.json`)
- DB populated to `10,500` companies, `4,500` quarantined/rejected, `10,505` jobs, `15,220` founders, `30,000` `review_cases`, `15,000` `validation_history` (`72.62 MB` total SQLite footprint).
- Live System 2 cycle: `due_query_ms = 3.74 ms`, `157/157` ATS refreshes OK (`1,686` opened, `440` updated), `50/50` native stale OK, `30/30` quarantine retries (`6` recovered to `APPROVED`, `24` backed off), `3,203` dead companies parked (`0` wasted crawls), `23.04s` total runtime.

### D. Automated Tests & Archive Audit
- `pytest -v tests/`: **`46 / 46 PASSED`** (`14` v4 regressions + `5` quality gate + `4` archive integrity + `20` failure-injection scenarios + `3` System 2 / B2 / Zip / TinyFish tests).
- `scripts/archive_audit.py`: **`1,999 / 1,999` (`100%`)** archived JSON files schema- and SHA-256-verified.

---

## 4. Recommended Production Architecture (`500` Companies/Day)
- **Supabase Project #1 (Production Data Only):** Clean `companies`, `jobs`, `founders`, `funding_events` (`~55–65 MB` steady state — well inside `500 MB` free tier).
- **Cloudflare R2 (`10 GB` Free, `$0` Egress):** Full 27-field quarantine/rejection JSON audit logs (`~150/day` = `~0.23 GB/year`, `2.3%` of free tier).
- **GitHub Actions Cron:**
  - `06:00 UTC` — System 1 (`scripts/stress_test.py` / discovery batch `500/day`, `workers=10`, `TINYFISH_API_KEY` + `R2_*` + `TELEGRAM_*`).
  - `18:00 UTC` — System 2 (`scripts/refresh_due_v5.py --jobs-limit 400 --stale-limit 75 --quarantine-limit 50 --prune-days 30`).
- **Telegram Bot:** Anti-flooding priority alerts + 1 grouped digest + 1 daily summary (`<=10` messages/run, linking directly to R2 JSONs).

---

## 5. Future Ideas & Next Roadmap (`v5.5+`)
1. **Direct Supabase REST + R2 Production Sync Driver:** Bridge `V5StagingStore` to live Supabase Project #1 PostgREST (`supabase_v5_schema.sql`) with `7-day` shadow soak in `v5_staging` before cutover.
2. **Axiom / OpenTelemetry Event Stream:** Stream per-run summary JSONs (`duration_s`, `429_rate`, `quarantine_rate`, `jobs_opened/closed`) to Axiom's `500 GB/mo` free tier for time-series alerting without touching Postgres storage.
3. **Selective Headless Playwright Fallback (`<5%` Hard SPAs):** Run headless Chromium inside GitHub Actions **only** when `static_html + TinyFish + Jina` all return an empty `<220`-char SPA shell (`~15–20` sites per `500` batch = `<45s` overhead).
4. **Founder LinkedIn & Funding Enrichment via `TINYFISH_API_KEY`:** Enable `run_exa=True` (which routes automatically to `TinySearch` 12k/day free when `TINYFISH_API_KEY` is set) during live `500/day` runs to lift verified LinkedIn & funding coverage from `missing` to `>75%`.
5. **Automated Weekly Reprocessing PR / Digest:** Run `scripts/weekly_review.py` every Sunday to surface top recurring `root_cause_group` items in Telegram/Notion and auto-verify fixes against Dataset A & B before promoting quarantined companies.
6. **Job Description & Embedding Deduplication:** Hash full normalized job descriptions (`sha256`) alongside `(company_domain, title)` so reposted roles with slightly tweaked titles are linked cleanly rather than creating churn.
