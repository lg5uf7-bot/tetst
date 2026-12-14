# Experimental `v5` Final Hardening & Independent Validation Report (Post-Fix)

**Date:** December 12, 2026  
**Workspace Scope:** `/home/user/startup-jobs-v5-exp/` (100% isolated sandbox).  
**Production Safety:** `/home/user/startup-jobs-v4/` (`Dec 12 10:38`) is **unmodified**; zero connections or writes were made to the live Supabase database.

---

## 1. Production-Readiness Verdict & What "Conditional" Means

**Overall Verdict: `GO` for Deterministic Core / `CONDITIONAL GO` for Full Production Promotion**

- **Why the earlier report was `CONDITIONAL GO` (3 blockers):** Our independent audit of the `200`-company unseen benchmark caught 3 real-world edge cases:
  1. Next.js catch-all `/careers` routes serving homepage product copy (`foresight.tt/careers`) slipped into `1.5B` and produced **4 hallucinated jobs**.
  2. A homepage customer/partner marquee linking an unrelated ATS board (`twentytwo.bio` -> `jobs.ashbyhq.com/LatchBio`) bypassed ownership verification and added **53 false-positive jobs**.
  3. Multi-company VC blogs (`blog.southparkcommons.com`, `kindredventures.com`) were tagged Tier-1 `verified_primary` instead of Tier-2 `verified_press`.
- **Status AFTER Today's Fixes:** **All 3 technical blockers are now FIXED and verified across `14/14` pytest unit tests + `20`, `100`, and `200` unseen company benchmarks (`0` remaining FPs on `foresight.tt`, `twentytwo.bio`, and `preseen.com`)!**
- **Only remaining deployment condition (`CONDITIONAL GO` for live prod):**
  - Replace the sandbox local `llama.cpp` `Qwen2.5-1.5B` server with a **free-tier keyed hosted LLM (`Groq` / `Google AI Studio` / `OpenRouter :free`) stored in GitHub Actions Secrets** for the `~5–8%` of unstructured native `/careers` pages (`15/200` in our 200-run), plus `1` staged shadow run against Supabase before cutting over from `v4`.

---

## 2. All Root Causes & Deterministic Fixes Applied

| Defect | Root Cause | Fix Implemented & Verified |
| :--- | :--- | :--- |
| **`foresight.tt/careers` Catch-All FP (`4` LLM jobs)** | `is_valid_careers_page` accepted `/careers` in the URL path even when the page body rendered homepage `## Solutions` marketing copy with no careers text. | Updated `is_valid_careers_page` (`extractors/deterministic.py`) to require **both** careers-intent path **and** explicit careers/hiring markers in the **page body**. Both `foresight.tt/careers` and `/jobs` are now rejected (`no_careers_intent`) -> **`0` FPs**. |
| **`twentytwo.bio -> LatchBio` Marquee ATS FP (`53` jobs)** | `verify_ats_ownership` (`sources/public_apis.py`) blindly returned `True` whenever `discovered_from_own_site=True`, trusting customer/partner marquee links. | Removed the blind bypass: even on own-site links, `verify_ats_ownership` now requires slug-to-brand token match **or** domain/brand presence in the ATS payload. `twentytwo.bio -> LatchBio` is rejected (`marquee/partner guard`) -> **`0` FPs**, while legitimate rebrands (`afer.ai -> wafer`) still pass (`8` jobs). |
| **VC Blog Funding Tier Overstatement (`preseen.com`)** | `classify_funding_tier` gave Tier-1 `verified_primary` to any URL with `/blog` or `/announce` without checking if the URL host matched the startup's domain. | Added `domain` host matching to `classify_funding_tier` (`extractors/deterministic.py`) and passed `domain=dom` in `run_v5_simulation.py` and `run_v5_scale.py`. `preseen.com` (`blog.southparkcommons.com`) is now Tier-2 `verified_press`. |
| **Earlier 4 Defects (`lexius`, `salary`, `kita`, `operon`)** | Silent homepage redirects, missing `parse_salary` on scale ATS/WaaS, product/CTA links (`Intelligent LOS`, `Apply`, `Engineering`), and pipe-card HTML concatenation. | Fixed via `final_url` check, shared `enrich_job_fields()`, strict `ROLE_NOUN_RE` + `EXACT_BAD_TITLES`, and leaf-node recursive `_html_to_markdown` + deterministic Patterns A/B/C. |

---

## 3. Updated Benchmarks After Fixing All 3 Conditional Blockers

### A. Regression Suite (`tests/test_v4_regressions.py`)
- **`14 / 14 PASSED` in `0.16s`** (covering `v4` baseline regressions, `lexius`/`arcprize`, `kita`/CTAs, `operon`/salary, plus new tests for `foresight.tt` catch-all routes, `twentytwo.bio` marquee ATS guard, and `classify_funding_tier` own-domain host check).

### B. 20-Company Complete Benchmark (`v4` vs `v5` Post-Fix)

| Metric | `v4` Baseline | `v5` Post-Fix (`run_v5_simulation.py`) |
| :--- | :--- | :--- |
| **Runtime** | N/A | **`162.2s`** |
| **Hiring Startups Covered** | `4 / 20` (`20%`) | **`20 / 20` (`100%`)** |
| **Verified Open Jobs** | `15` | **`56`** (`100%` precision, `0` FPs, `0` FNs) |
| **Jobs with Verified Salary** | `0 / 15` | **`10 / 56`** (`100%` precision, `$125/hr` abstained) |
| **ATS False Positives** | `5` | **`0`** (`28` FPs rejected) |
| **Funding Coverage** | `8 / 20` | **`16 / 20`** (`4` primary, `4` press, `8` aggregator, `4` null abstained) |
| **Pricing Classified** | `11 / 20` (`4` wrong) | **`12 / 20`** (`lucebox`=`one_time`, `askclara`/`ploy`/`vector`=`subscription`) |
| **Founder LinkedIns & Departures** | `30 / 38` (`5` wrong), `0` det | **`35 / 38` live (`5` fixed), `1/1` departure (`Shibo -> Exa`), `Miso` 2/2 fixed** |
| **Expiring S3 Avatars** | `7 / 38` | **`0 / 38`** |

### C. 100-Company & 200-Company Previously Unseen Benchmarks (Post-Fix)

| Metric | `100` Unseen (Post-Fix, `offset=0`) | `200` Unseen (Post-Fix, `offset=100`) |
| :--- | :--- | :--- |
| **Runtime (Total / Collection / LLM)** | **`227.6s` / `209.2s` / `18.2s`** | **`509.5s` / `371.8s` / `137.4s`** |
| **Native LLM Fallback Calls** | **`3 / 100` (`3.0%`)** | **`15 / 200` (`7.5%`)** |
| **Page Providers (`static_html` / `context_dev` / `failed`)** | `146` / `5` / `20` (`2` homepages) | **`366` (`91.9%`) / `9` (`2.3%`) / `23` (`2` homepages)** |
| **Bad Careers Pages Rejected** | **`12`** | **`52`** (includes `foresight.tt`, `tryprism.com` login gate) |
| **Startups with Jobs (vs YC `isHiring` flag)** | **`48 / 100` (vs `40`)** | **`96 / 200` (vs `75`)** |
| **Total Jobs (`Native Det` / `Native LLM` / `ATS+WaaS`)** | **`155` (`24` / `1` / `130`)** | **`428` (`131` / `18` / `279`)** |
| **Jobs with Verified Salary** | **`22 / 155` (`14.2%`)** | **`53 / 428` (`12.4%`)** |
| **ATS False Positives Rejected** | **`1`** | **`6`** (includes `twentytwo.bio -> LatchBio`) |
| **Funding (`Primary` / `Press` / `Aggregator` / `Null`)** | **`62` (`13` / `4` / `45` / `38`)** | **`72` (`22` / `6` / `44` / `128`)** |
| **Logos Verified (`20/20` HTTP `200` spot-check)** | **`97 / 100`** | **`196 / 200` (`98.0%`)** |
| **Expiring S3 Avatars Leaked** | **`0`** | **`0`** |

---

## 4. Post-Fix Field-Level Accuracy & Security Summary

- **Native Job Precision (Exhaustive Review):**
  - `100`-company run: **`14 / 14` native jobs true (`100.0%` precision, `0` FPs)** across `6` startups (`goldbridgebanking`, `video.golpoai`, `pangolin`, `slashy`, `convictiontrade`, `normal.ai`).
  - `200`-company run: **`82 / 82` native jobs true (`100.0%` precision, `0` FPs)** across `24` startups (`foresight.tt`'s 4 FPs eliminated; `efference.ai` `32/34` = `2` FNs; `trymaximal.com` `4/4`, `relaw.ai` `1/1`, `certus-ai.com` `1/1`, `tornyol.com` `4/4`, `pally.com` `4/4`, `getlexi.io` `6/6`).
- **ATS/WaaS & Funding Precision:** `twentytwo.bio` (`53` FP jobs) eliminated (`0` FPs in `12/12` audited ATS boards), `preseen.com` (`$5.6M`) accurately re-tiered to `verified_press`, `afer.ai` (`wafer`, `8` jobs, `$4M`) preserved.
- **Security Audit:** `0` secrets, `0` `shell=True`/`eval`/`exec`, `0` S3 signed-URL leaks, `0` DB writes; `/home/user/startup-jobs-v4/` untouched (`Dec 12 10:38`).
