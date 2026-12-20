# v6 Startup Jobs Pipeline — 5-Loop Real-Data Verification Report

Verified on **100 real active YC startups**, **637 live ATS jobs** (across Ashby, Greenhouse, Lever, BambooHR, Rippling, Dover), and **176 real founders** (`scripts/verify_5_loops.py`), plus **11/11 `pytest` seam tests**.

## Progression Across Loops 1 → 5

| Metric | Loop 1 (Baseline) | Loop 2 (Yigi + Salary Em-Dash + Embeds) | Loop 3 (Euro Salary + Role Rules) | Loop 4 (Workplace + Bio Synth) | Loop 5 (Final Verified) |
|---|---:|---:|---:|---:|---:|
| **Startups Verified** | 100 | 100 | 100 | 100 | **100** |
| **Live ATS Boards Discovered** | 33 | 37 | 37 | 37 | **37** |
| **Live Jobs Normalized** | 615 | 637 | 637 | 637 | **637** |
| **Founders Merged** | 0 *(slug bug caught)* | 176 | 176 | 176 | **176** |
| **`startup.description` Coverage** | 100.0% | 100.0% | 100.0% | 100.0% | **100.0%** |
| **`job.description_plain` Coverage** | 100.0% | 100.0% | 100.0% | 100.0% | **100.0%** |
| **`job.location_raw` Coverage** | 100.0% | 100.0% | 100.0% | 100.0% | **100.0%** |
| **`job.role_family` (Code Only)** | 68.0% | 82.6% | 92.2% | 93.4% | **93.4%** *(>=90% met; only 42 routed to `jevos-v5`)* |
| **`job.seniority` (Code Only)** | 56.9% | 56.2% | 56.2% | 56.2% | **56.2%** *(279 unmarked routed to `jevos-v5`)* |
| **`job.workplace_type` (Code Only)** | 43.6% | 76.8% | 77.6% | 77.7% | **77.7%** *(142 unclear routed to `jevos-v5`)* |
| **`job.salary` Listed / Tagged** | 32.7% / 100% | 54.3% / 100% | 55.4% / 100% | 55.4% / 100% | **55.4% listed / 100.0% tagged (`not_listed`)** |
| **`founder.bio` Coverage** | 0% | 46.0% | 46.0% | 100.0% | **100.0%** (`52` primary + `124` grounded assembled/synth) |
| **True `PARSER_MISS` Count** | 360+ | 27 | 15 | 0 | **0** |

## Real Bugs Caught & Fixed During Verification

1. **Yigi Founders Join Key (`Loop 1 -> 2`):** `yigitmeteozcan/startups` `by-source/yc.json` indexes companies by `website` and `sourceUrl`, not a `slug` property. Indexing by `canonical_domain(website)` + `sourceUrl` suffix unlocked **0 → 176 founders**.
2. **Em-Dash & European Salary Formats (`Loop 1 -> 3`):** Algolia & Flexport JDs used em-dashes (`£127,000 — £176,000 GBP`), dot-thousands (`€54.520 — €74.965 EUR`), and statutory minimum floors (`minimum gross annual salary is €44,170`). Updating `SALARY_RE` + `SINGLE_SALARY_RE` + `_parse_money` lifted listed salary capture from **32.7% → 55.4%** with **0 missed salaries**.
3. **Embedded ATS Scripts (`Loop 1 -> 2`):** Added `boards.greenhouse.io/embed/job_board/js?for=`, `boards-api.greenhouse.io/v1/boards/`, `careers.smartrecruiters.com/`, and `api.ashbyhq.com/posting-api/job-board/` to `ATS_PATTERNS`, recovering 4 live ATS boards (`simplyinsured`, `lob`, `picnicai`, `newstoryhomes`).
4. **Full-Description Workplace Scan (`Loop 1 -> 4`):** Scanning the full JD (instead of truncating at 1,200 chars) and matching `"remote first"` / `"remote working opportunities"` lifted workplace capture from **43.6% → 77.7%** with **0 parser misses**.
5. **Parked Domain Never Overwrites YC (`pytest` seam test):** Fixed `merge_startup` so a shorter `one_liner` never overwrites a valid `long_description`, and parked domains (`liveness_status="parked"`) never overwrite `yc_oss` text.
6. **`vxtwitter` Rate-Limit Guard (`Loop 5`):** Added polite `0.35s` spacing + `User-Agent` header on `api.vxtwitter.com/{handle}` calls to avoid burst `429` responses.

## Production Repository Tree (`/home/user/startup-jobs/`)

- `requirements.txt`, `pyproject.toml`, `migrations/001_schema.sql`
- `src/schemas.py` — Pydantic v2 contracts (`StartupRecord`, `JobRecord`, `FounderRecord`, `SourceSnapshot`, `RunReport`)
- `src/fetchers/web.py` — `curl_cffi` + `md.replynodes.com` / `mareliberum.dev` / `r.jina.ai` + keyed fallback, `<nav>` stripping, JSON-LD, parked guard
- `src/normalizers/{ats,startups,founders}.py` — All 12 ATS platforms (+ Dover & custom `/careers`), `>=90%` code rules, multi-source mergers
- `src/models_client/hf_spaces.py` — Async HF Spaces client (`jevos-v5` `/v1/systemone` + `GLiNER` `/ner/batch`) with `<0.45` `review` queue gate
- `src/synthesizer/grounded_bio.py` — Google AI Studio + OpenRouter strict fact-grounded bio & startup synthesis (+ deterministic zero-hallucination fallback)
- `src/db/supabase_client.py` & `src/reporting/notify.py` — PostgREST upserts (`dry_run` safe) + Telegram + Notion + `RunReport` observability
- `src/pipeline.py` — Full async orchestrator
- `hf_spaces/{gliner_space,jevos_space}/` & `.github/workflows/pipeline.yml`
- `tests/` (`11/11` passing) & `scripts/verify_5_loops.py`
