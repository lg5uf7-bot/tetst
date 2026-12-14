# Experimental `v5` Independent Validation Report (`v4` vs `v5`)

**Validation Date:** December 12, 2026  
**Scope & Isolation:** Executed strictly inside `/home/user/startup-jobs-v5-exp/`. Production `/home/user/startup-jobs-v4/` (`Dec 12 10:38`) and the live Supabase database were **not modified** and **zero writes** were sent to production.  
**Audit Standard:** Zero reliance on `v5`'s self-reported confidence scores or labels. Every record was audited directly against live ATS APIs, raw crawled pages, public registries, HTTP status checks, and live burst tests.

---

## 1. Executive Verdict: Production Readiness

**Verdict: CONDITIONAL NO-GO FOR UNATTENDED FULL PRODUCTION WITHOUT API KEY / REDIRECT GUARD; READY FOR STAGED HYBRID DEPLOYMENT OF DETERMINISTIC CORE.**

- **What improved dramatically over `v4`:** Deterministic & zero-auth API upgrades (`Dover` 3-step API, `WaaS` Inertia.js `data-page`, ATS anti-collision ownership gate, permanent avatar sanitization, per-role salary windowing, SEC/press funding corroboration, and `static_html`-first extraction) eliminated **`100%` of `v4`'s ATS false positives (`5 -> 0`, `28` rejected)**, eliminated **`100%` of expiring S3 avatars (`7 -> 0`)**, raised hiring startup coverage on the 20-startup benchmark from **`4/20` (`20%`) to `20/20` (`100%`)**, raised verified jobs from **`15` to `53`**, and corrected **`5/38` founder LinkedIns** plus **1 true founder departure (`Shibo Zhou -> Exa`)**.
- **Why full unattended LLM production is a Conditional No-Go today:**
  1. **Zero reliable free keyless hosted LLM APIs exist** as of Dec 2026 (`llm7.io` returns `401 invalid_api_key`; `text.pollinations.ai` returns `402 Payment Required` after 1 call; GitHub Models retired July 30, 2026).
  2. **Local `1.5B` GGUF (`Qwen2.5-1.5B-Q3_K_M`) is viable ONLY as a constrained narrow extractor** (`210s` for `20` startups on 2 vCPU; misses multi-role bullet-link cards like `operonsolutions.com/en/careers` where it found `1/4` native roles, and hallucinated `9` jobs in the `100`-startup run when `lexius.ai/careers` soft-redirected HTTP `200` to its homepage).
  3. **In production, replace local `1.5B` with a cheap/free keyed API (e.g., Groq / Google AI Studio / OpenRouter `:free`) OR add a strict final-URL redirect & careers-intent gate before any native-page LLM call.**

---

## 2. Ground-Truth Accuracy & Completeness (`v4` vs `v5` on 20 Benchmark Startups)

Verified directly against live Ashby/Rippling/Dover APIs, WaaS JSON, raw homepage/careers/pricing Markdown, LinkedIn/YC snippets, and HTTP liveness checks (`20/20` websites `200`, `20/20` logos `200`, `24/24` avatars `200`, `47/47` initial + `53` total jobs `200`, `35/35` verified LinkedIns live `200`/`405`).

| Field / Dimension | `v4` Baseline | `v5` Final Verified | Ground-Truth Audit Notes & Remaining Gaps |
| :--- | :--- | :--- | :--- |
| **Hiring Startups Covered** | `4 / 20` (`20%`) | **`20 / 20` (`100%`)** | Fixed `autostep.ai` (Dover API) + `15` WaaS/native companies. |
| **Total Open Jobs** | `15` | **`53`** | **Verified TP:** `53/53`. **Remaining FNs (`3`):** `operonsolutions.com/en/careers` lists `4` bullet-link roles (`FDE`, `ML Engineer`, `AI Engineer`, `Co-founder, Industry`); `v5` captured `Founding FDE` + `Co-founder, Industry` or `1` WaaS role depending on run due to concatenated `[TitleDescription](url)` HTML links (`1.5B` missed `ML Engineer`, `AI Engineer`, `Co-founder, Industry` in final run). `vectorlegal.com` Rippling API (`5` active) matches official ATS; older WaaS `ECVC Associate` appears closed on Rippling. |
| **Jobs with Verified Salary** | `0 / 15` (`0%`) | **`10 / 53` (`18.9%`)** | Live-verified: `generalastro.com` (`3x` `$140K–$200K`), `misolabs.ai` (`$400K–$500K`), `ploy.ai` (`$100K–$115K` AE), `sunflowerclinic.com` (`$60K–$90K` Therapist + correct abstention on `$125/hr` PMHNP), `oxus-ai.com` (`$150K–$250K` Engineer + `$100K–$300K` Auditor), `frontier.site` (`2x` `£90K–£250K GBP`). **100% precision (0 FPs).** |
| **ATS False Positives** | `5` (`25%` polluted) | **`0`** (`28` rejected) | `clara.bamboohr`, `ashby:render`, `zoho:voxus`, `humwork.bamboohr`, `ashby:autumn`, etc. all blocked by `verify_ats_ownership`. |
| **Funding Coverage & Honesty** | `8 / 20` (`40%`) | **`16 / 20` (`80%`)** | **Tier 1 (`verified_primary`, `4`):** `askclara` (`$12M`), `operonsolutions` (`$700K`), `ploy` (`$27M`), `vectorlegal` (`$5.19M` — fixed `"saved $160M"` FP). **Tier 2 (`verified_press`, `4`):** `catchbackcards` (`$8M` GoBigNews; note founder LinkedIn also states exact `$7.8M`), `frontier` (`$10M` WSGR), `sunflowerclinic` (`$10M` TechFundingNews), `waddlelabs` (`$19M` official YC job post). **Tier 3/4 (`aggregator_estimate`, `8`):** `autostep` (`$500K`), `autumn` (`$500K`), `gru` (`$600K`), `humwork` (`$500K`), `misolabs` (`$500K`), `os3` (`$500K`), `oxus` (`$500K`), `tryrender` (`$2M`). **Remaining FNs (`2`):** `voltairlabs.com` (`$2.5M` reported in `v4` / press not retrieved by single search query) & `generalastro.com` (`$600K` reported in `v4`). `colony.tech` & `lucebox.com` truly undisclosed (`$0`). |
| **Pricing Model** | `11 / 20` (`4` FPs/wrong) | **`11 / 20` verified** | Fixed `askclara.com` (`$25/monthHSA/FSA` -> `subscription`), `tryrender.ai` (`$49.50 a month` -> `subscription`), `vectorlegal.com` (`monthly retainer` -> `subscription`), `gru.space` (`"/moon"` FP -> `unknown`), `os3robotics.com` (`$1,800/mo` -> `subscription`). |
| **Founder LinkedIns Verified** | `30 / 38` (incl. `5` wrong/stale) | **`35 / 38` (`92.1%`)** | Fixed `5` wrong/missing slugs (`Janet Liu -> liujanet8`, `Melinda Liu -> melinda-314-liu`, `Michael Domarkas`, `Anderson Chen`, `Hanming Ye`). **Remaining gaps (`3`):** `Shibo Zhou` (departed), `Chris Hailey` (`operonsolutions`), `Yiding Song` (`waddlelabs`) lack public indexed LinkedIn match in search. |
| **Founder Departures & Titles** | `0` detected (`1` FN, `Miso` flipped) | **`1 / 1` detected (`Shibo Zhou -> Exa`), `0` FPs** | Fixed `6` `1.5B` false departures (`Shiv Kampani`, `Rad El Gharbi`, `Adam Walker`, `Alessandro Puppo`, `Danny Chmaytelli`, `Mitch Duncombe`) + `Bram Schork` tagline pollution (`"Superintelligent space Robots"` -> `Co-Founder & CEO`). Fixed `Cassidy Dalva` (`Co-Founder & President`). **Minor remaining defect:** `Aoden Teo` stayed `Co-Founder` instead of `Co-Founder & CEO`. |
| **Expiring S3 Avatars** | `7 / 38` (`18.4%`) | **`0 / 38` (`0%`)** | `sanitize_avatar_url` strips `X-Amz-Signature` URLs; all `24` retained avatars returned HTTP `200`. |
| **Company Logos** | Unverified | **`20 / 20` (`100%` HTTP `200`)** | Zero-cost HTML icon + unavatar/Google favicon fallback. |

---

## 3. LLM Error Analysis & Smallest-Model Benchmark (`20` Standard + `8` Hard Tasks)

All local GGUFs were benchmarked in `llama.cpp b13171` (`-c 2048 -t 2`) within the sandbox's **`1,471 MB` available RAM (`0` swap)** on the exact same `20` tasks (`bench_llms.py`) plus `8` hard Phase-1 failure cases (`bench_llms_v2.py`).

| Model | Size / Runtime | `20`-Task Accuracy | Valid JSON | Hallucination | `8` Hard Founder Cases | Verdict |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `Qwen2.5-0.5B-Q4_K_M` | `469 MB` / `5.8s` | `25–30%` | `80–90%` | `20.0%` | — | **FAIL** (rubber-stamps ATS FPs) |
| `Qwen3-0.6B-Q4_K_M` | `379 MB` / `32.5s` | `10.0%` | `40.0%` | `10.0%` | — | **FAIL** (`<think>` loop stalls 2 vCPU) |
| `Llama-3.2-1B-Q4_K_M` | `771 MB` / `8.21s` | `30.0%` | `80.0%` | `15.0%` | `7/8` (missed `Shibo` departure) | **FAIL** (`0/6` enrichment, failed ATS gates) |
| `SmolLM2-1.7B-Q4_K_M` | `1,007 MB` | `0.0%` | `10.0%` | `0.0%` | `0/8` (crashed/OOM after 2 calls) | **FAIL** (unstable in `1.47 GB` RAM) |
| `Qwen2.5-1.5B-Q3_K_M` (Old Prompt) | `882 MB` / `9.45s` | **`70.0%`** | **`100.0%`** | **`0.0%`** | `3/8` (`5` FP departures) | **PARTIAL** (broken on `"CURRENT"|"DEPARTED"`) |
| **`Qwen2.5-1.5B-Q3_K_M` + Extractive `current_employer` QA** | `882 MB` / `5.1s` | **`70.0%`** | **`100.0%`** | **`0.0%`** | **`8/8` (`100%`)** | **MINIMUM VIABLE LOCAL** (for narrow extraction only) |
| `hosted_pollinations` (`openai-fast` / `openai`) | Hosted | `10.0%` | — | — | — | **FAIL** (`402/429` after 1 call; `5/6` HTTP `402`) |
| `api.llm7.io/v1` (`Bearer unused`) | Hosted | `0.0%` | — | — | — | **DEAD** (`HTTP 401: invalid_api_key`) |

**Key Root-Cause Finding:** Asking `1.5B` to classify `"CURRENT" | "DEPARTED"` with negative rules (`"prior jobs do NOT mean departed"`) caused **`6/38` false departures** because the model latched onto `"Former"`/`"Ex-"`/`"DEPARTED"` tokens. Switching to **extractive QA (`"What is {fn}'s current employer name?"`) + departure-cue verification** achieved **`8/8` (`100%`)** with zero false positives.

---

## 4. External Service Stress Test, Rate Limits, ToS & Pruning

Every external service tested in `v5` underwent live 8-request burst testing (`audit_external_services.py`), 75-URL local fallback ablation, and official pricing/ToS inspection:

| Service | Live Burst Test (`8` reqs) | Real Free Limits & Licensing | Extraction / Search Quality | Final Action |
| :--- | :--- | :--- | :--- | :--- |
| **Local `static_html` (`urllib` + `bs4`)** | Unlimited (`0.25s`/URL) | `$0`, zero keys, zero rate limits | **`93.3%` (`70/75`)** on 20 startups; **`87.5%` (`140/160`)** on 100 startups | **KEEP (Primary Tier 1)** |
| **`Context.dev` (`/v1/web/scrape` & `/search`)** | Scrape: `8/8` `200` (`2.4s`); Search: `7/8` `200`, `#8=429` | Documented keyless (`10 req` burst, `Retry-After: 5`) + `1,000` free credits/mo (no card) | **`94.4%`** search acc; `9,056c` on JS-only `generalastro.com` | **KEEP (JS-only fallback + backup search)** |
| **`Exa MCP` (`mcp.exa.ai/mcp`)** | `8/8` `200` (`0.18s` avg) | Keyless MCP + `$10/mo` + `$10` bonus free tier (no card) | **`88.9%`** search acc, fastest latency | **KEEP (Primary Search)** |
| **`markdown.new`** | **`0/8` (`8x HTTP 429`)** | Undocumented CF worker, `500 req/day/IP` exhausted under batch load | `74.1%` extraction | **PRUNED** (unreliable `429` under batch load) |
| **`r.jina.ai`** | **`0/8` (`8x HTTP 403` UA block)** | `20 RPM` keyless; free key (`10M` tokens) is **`CC-BY-NC` (non-commercial)** | Used `0/75` times in run | **PRUNED** (unnecessary + `CC-BY-NC` license) |
| **`Tavily` (keyless)** | Not needed | `1,000`/mo; **ToS bans disclosing benchmark analysis** | `83.3%` search, `66.7%` extract | **PRUNED** (worse than Exa/Context + ToS restriction) |
| **`Firecrawl` (keyless)** | `8/8` `200` (`0.8s`) | `1,000` credits/mo (`10 req/min` on free key; shared keyless) | `85.2%` extract | **PRUNED** (redundant once `static_html` + `Context.dev` cover `100%`) |
| **`Defuddle.md` / `DDG HTML`** | `DDG`: `202` CAPTCHA (`0%`) | `DDG` blocks automation | `66.7%` / `0%` | **PRUNED** |
| **Zero-Auth Public Registries (`YC OSS`, `WaaS Inertia`, `Ashby`, `GH`, `Lever`, `Rippling`, `Dover`, `SEC EDGAR`, `GitHub`)** | `200` across all tested | `$0`, official public JSON APIs (`SEC`: `10 req/s`) | Structured ground truth | **KEEP (Core Backbone)** |

**Result:** External web/search vendors pruned from **8 down to 2** (`Exa MCP` + `Context.dev`), reducing external scrape calls by **`>90%`** (`140/160` pages served locally in `static_html`).

---

## 5. `v4` Regression Suite & 100-Startup Scale Validation

- **`v4` Regression Suite (`tests/test_v4_regressions.py`):** **`8 / 8 PASSED` (`0.03s`)** covering ATS FP rejection, Dover/WaaS `20/20` hiring, hourly PMHNP abstention + GBP/per-role salaries, `/monthHSA` + `"a month"` + `"/moon"` pricing guards, S3 avatar rejection, founder LinkedIn anti-collision + departure/title guards, funding tier honesty, and native career window slicing.
- **100-Startup Unseen Scale Run (`run_v5_scale_100.py` on `100` active `2026` YC startups):**
  - **Runtime & Resources:** **`260.08s` total** (`137.17s` concurrent 8-worker collection + `122.65s` for `18` selective `1.5B` calls; stayed within `1.47 GB` RAM and `0` rate-limit failures).
  - **Provider Split (`160` pages):** `static_html = 140` (`87.5%`), `context_dev = 5` (`3.1%`), `failed = 15` (`9.4%` — mostly `404` `/careers`/`/pricing` probes; `1` homepage failure).
  - **Yield:** `35/100` startups with jobs (`96` total jobs vs `23/100` flagged `isHiring` on YC), `3` ATS false positives rejected (`foresight.tt`, `mantisbiotech.com`, `tryasimov.ai`), `50/100` funded (`9` Tier 1/2 verified, `41` Tier 3/4 aggregator), `36/100` pricing classified, `97/100` logos verified, `0` S3 avatars leaked.
  - **2 Real Defects Surfaced by Spot-Checking the 100-Startup Output (Must Fix Before Production):**
    1. **Soft-Redirect Homepage FP (`lexius.ai`):** `https://lexius.ai/careers` redirected HTTP `200` back to `https://lexius.ai/` (homepage), causing `1.5B` to hallucinate `9` roles from marketing text. Fix: reject `/careers` pages whose final redirected URL equals the homepage or lacks careers-intent headings (`open roles`, `open positions`, `apply`).
    2. **Scale Runner Omitted `parse_salary` on ATS/WaaS Descriptions:** `jobs_with_salary` reported `0/96` in `run_v5_scale_100.py` because `collect_one` skipped running `parse_salary` on ATS/WaaS job descriptions (unlike the 20-startup pipeline, which extracted `10/53`).
    3. **Product-Feature False Positives on `kita.ai/careers`:** `1.5B` extracted `2` product names (`Intelligent LOS`, `Kita Capture`) alongside `2` roles (`AI Underwriter`, `AI Credit Officer`).

---

## 6. Security & Isolation Verification

- **Isolation:** `/home/user/startup-jobs-v4/` verified untouched (`Dec 12 10:38` timestamps); all code, caches, benchmarks, and reports reside solely in `/home/user/startup-jobs-v5-exp/`.
- **Security Findings Carried Forward:** `v5` resolves `v4`'s expiring S3 avatar leakage (`7 -> 0`), ATS ownership spoofing (`5 -> 0`), and external-service ToS/NC risks (`r.jina.ai`, `Tavily` removed), while eliminating `0` hardcoded secrets (all active components are keyless or public registries). Production deployment will still require adding a final-URL redirect check on native `/careers` crawls and pairing the deterministic core with a free-tier keyed LLM (`Groq` / `Google AI Studio` / `OpenRouter :free`) stored in GitHub Secrets rather than running `1.5B` on a 2-vCPU runner.
