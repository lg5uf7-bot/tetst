# Free Startup Intelligence Ecosystem Research, Empirical Benchmarks & Experimental `v5` Report

**Date:** November 21, 2026 (sandbox benchmark run against live Supabase `v4` audit dataset `xskurgwtflpglyuvpzrz`)  
**Workspace Sandbox:** `/home/user/startup-jobs-v5-exp/` (`/home/user/startup-jobs-v4/` left 100% untouched; nothing deployed)

---

## Executive Summary

We conducted an independent 2026 ecosystem investigation, ran live empirical benchmarks across **8 URL-to-Markdown extractors**, **5 keyless search providers**, **7+ public APIs**, **12+ unauthenticated ATS job feeds**, and **5 LLM configurations** (`0.5B`, `0.6B-reasoning`, `1.5B`, keyless hosted `gpt-6-luna-classic`, and recorded `v4` Run `48890869024`), and built and audited an isolated **experimental `v5` pipeline** across all **20 baseline startups, 38 founders, and 47 discovered jobs**.

| Metric | `v4` Baseline (Run `48890869024`) | Experimental `v5` Sandbox | Change / Proof |
|---|---:|---:|---|
| **Startups with Live Jobs** | **4 / 20 (20%)** | **20 / 20 (100%)** | **+400%** via Dover API, WaaS Inertia JSON, Sunflower Ashby, native `/careers` |
| **Verified Open Jobs** | **15** | **47** | **+213%** (`0` garbage/tagline false positives in final audit) |
| **Jobs with Verified Salary** | **5** (in Supabase) | **8** | Added `frontier.site` (`$90k–$250k`), `oxus-ai.com` (`$150k–$250k`), `sunflowerclinic.com` (`$60k–$90k`) |
| **ATS False Positives** | **5** (`ats_review_queue` collisions) | **0** (`28` candidates rejected) | Anti-collision ownership gate blocked `clara`, `autumn`, `frontier`, `render`, `voxus`, `popstroke`, `Known` |
| **Startups w/ Funding Recorded** | **8 / 20 (40%)** | **16 / 20 (80%)** | **12** verified primary/press (`$5.19M` Vector Legal, `$10M` Sunflower, `$19M` Waddle Labs, `$27M` Ploy) + **4** Tier-4 estimates |
| **Verified Founder LinkedIns** | ~30 / 38 (2+ wrong collisions) | **35 / 38 (92.1%)** | Fixed `5` URLs incl. `oxus-ai.com` `Janet Liu` (`liujanet8`) & `Melinda Liu` (`melinda-314-liu`) |
| **Founder Role Corrections** | `Cassidy Dalva` CEO / `Aoden Teo` Co-Founder | **`Aoden Teo` CEO / `Cassidy Dalva` President** | Confirmed via LinkedIn + Aventure evidence |
| **Expiring S3 Signed Avatars** | **7 / 38 (18.4%)** | **0 / 38 (0%)** | Deterministic `X-Amz-Signature` sanitization |
| **Verified Company Logos** | Broken Clearbit (shut down Dec 2025) | **20 / 20 (100%)** | Website `icon`/`og:image` + Google Favicon fallback |
| **Browser / API Keys Required** | Playwright + Gemini + OpenRouter | **0 browsers, 0 user API keys** | Keyless cascade + local `Qwen2.5-1.5B` (`882 MB` GGUF) |

**Honest Caveat Exposed by Independent Audit:** While `local_qwen2.5_1.5b` achieved **100% JSON compliance**, **0% hallucination** on extraction benchmarks, **4/4** on native-page job extraction, and caught **Shibo Zhou's departure** from General Astronautics to Exa, it produced **6/38 false-positive departure flags** during the full 20-startup simulation when snippets mentioned founders' *prior* employers (`"Former YC Lawyer"`, `"Former at Notion"`). Nuanced temporal contradiction checking requires either a free-key **7B–70B+** model or strict post-founding regex/evidence gates rather than a 1.5B model.

---

## 1. Free Web Ecosystem Research & 2026 Empirical Findings

### 1.1 Dead, Retired, or Restricted Services Verified in 2026 Docs
- **GitHub Models:** **Retired July 30, 2026** (no longer an active free API tier).
- **Clearbit Logo API (`logo.clearbit.com`):** **Shut down December 2025**. Replaced by **Brandfetch** (`500K–1M/mo` free), **Logo.dev** (`500K/mo` free w/ attribution), **Unavatar.io** (`25/day` anonymous), and website `<link rel="icon">` / `og:image` + Google Favicon fallback.
- **Reddit `.json` & Free Data API:** Unauthenticated `*.json` endpoints **started returning `403 Forbidden` in late May 2026**; new free Data API OAuth applications **closed October 31, 2026**; remaining public access ends **March 2027** without a commercial contract (`~$0.24/1k calls`).
- **OpenCorporates API (`v0.4`):** **No free no-auth tier remains** (returns `401 Invalid Api Token`); free access is restricted to approved NGOs/journalists/academics; commercial floor is **£2,250/yr**.
- **Brave Search API:** Removed its no-card free tier (Feb 2026; requires credit card on file) and **prohibits AI benchmarking/evaluation** in ToS.
- **Mistral & Cerebras APIs:** Mistral has **no free API tier** (`Free mode` is Studio UI only; API returns `402`); Cerebras requires a card/paid billing for production API use.
- **Web2MD:** Capped at `3 req/day` (unviable).
- **YC Old Algolia (`45bwzj1sgc-dsn.algolia.net`) & `WaaSPublicCompanyJob`:** **Retired (`403` live)**. Replaced by official `api.ycombinator.com/v0.1/companies`, `yc-oss.github.io/api/companies/all.json`, and `workatastartup.com/companies/<slug>` Inertia.js `data-page` JSON.

### 1.2 Live Empirical Benchmark: URL-to-Markdown & Web Extractors (12 Hard Startup Pages)

Tested identically in `/home/user/startup-jobs-v5-exp/benchmarks/bench_extractors.py` across 12 real pages (`gru.space/careers`, `waddlelabs.ai/careers`, `jobs.dover.com/autostep`, `sunflowerclinic.com`, `lucebox.com`, `os3robotics.com`, `operonsolutions.com/en/careers`, `oxus-ai.com/careers`, `catchbackcards.com/careers`, `colony.tech/recruitment`, `frontier.site/careers/mts-eng/`, `workatastartup.com/companies/clara-2`):

| Extractor | Auth / Free Limits (2026 Docs) | HTTP 200 OK | Ground-Truth Fact Recall | Avg Latency | Avg Chars | Empirical Verdict |
|---|---|---:|---:|---:|---:|---|
| **`api.firecrawl.dev/v2/scrape`** | Keyless `/v2/scrape` + `1,000` free credits/mo (key) | **12/12** | **23/27 (85.2%)** | 4.08s | 24,887 | **#1 JS/SPA Renderer** (captured Dover & WaaS SPAs) |
| **`api.context.dev/v1/web/scrape`** | Keyless POST + `r.context.dev` + `1,000` free credits/mo (no card) | **12/12** | **22/27 (81.5%)** | 2.02s | 7,134 | **#2 Best All-Rounder** (2x faster than Firecrawl, captured Dover & WaaS!) |
| **`mcp.exa.ai/mcp` (`web_fetch_exa`)** | Keyless MCP (`urls` array) + `$10/mo` free key (no card) | **12/12** | **21/27 (77.8%)** | **0.13s** | 4,357 | **Fastest**, but missed WaaS SPA (`355` chars) |
| **`markdown.new`** | No key; `500 req/day/IP` (CF Workers AI -> Browser Rendering) | **12/12** | **20/27 (74.1%)** | 1.11s | 8,139 | Great primary for static/Next.js (`sunflowerclinic` pricing), failed Dover & WaaS |
| **`r.jina.ai`** | No key `20 RPM`; free key `500 RPM` (`10M` **CC-BY-NC** non-commercial tokens!) | **12/12** | **20/27 (74.1%)** | 2.21s | 9,927 | Good backup, but **non-commercial NC token license** & failed Dover (`0/3`) |
| **`static_bs4` (`httpx` + BS4)** | Local unlimited | 11/12 | 19/27 (70.4%) | 0.19s | 5,368 | Essential first pass (`<a href>` & JSON-LD), blind on Dover (`0/3`) & WaaS (`54` chars) |
| **`defuddle.md`** | No key; MIT local CLI also available | **12/12** | 18/27 (66.7%) | 0.51s | 4,119 | Clean article extraction, stripped Webflow careers (`1/3`) |
| **`api.tavily.com/extract`** | `X-Tavily-Access-Mode: keyless` + `1,000/mo` (ToS bans benchmark publishing!) | **12/12** | 18/27 (66.7%) | 0.33s | 2,967 | Stripped `lucebox.com` (`271` chars) & Dover (`0/3`); **excluded from v5 pipeline due to ToS** |

### 1.3 Live Empirical Benchmark: Keyless Search APIs (8 Real Audit Queries)

Tested identically in `/home/user/startup-jobs-v5-exp/benchmarks/bench_search.py` across funding, founder status, and LinkedIn identity queries:

| Search Provider | Auth / Limits | Queries OK | Expected Fact Recall | Avg Latency | Verdict |
|---|---|---:|---:|---:|---|
| **`api.context.dev/v1/web/search`** | Keyless POST + `1,000` credits/mo free key | **8/8** | **17/18 (94.4%)** | 1.96s | **Highest recall** (`sunflower` `$10M`, `voltair` `$2.5M`, `oxus` `liujanet8`) |
| **`mcp.exa.ai/mcp` (`web_search_exa`)** | Keyless MCP + `$10/mo` free key (no card) | **8/8** | **16/18 (88.9%)** | **0.20s** | **10× faster** than peers, rich full-text highlights |
| **`api.tavily.com/search`** | `X-Tavily-Access-Mode: keyless` | **8/8** | 15/18 (83.3%) | 0.79s | Good recall, but ToS prohibits publishing benchmark analysis |
| **`api.firecrawl.dev/v2/search`** | Keyless POST | **8/8** | 13/18 (72.2%) | 1.87s | Reliable fallback |
| **`html.duckduckgo.com`** | No key | **0/8 (`202`)** | **0/18 (0.0%)** | 0.10s | **Blocked by anti-bot `202` challenge** in cloud IPs (`v4` failure confirmed) |

### 1.4 Public Structured APIs Verified Live (Zero Keys Required)
- **YC Official (`api.ycombinator.com/v0.1/companies`) & `yc-oss` (`all.json`):** Zero-auth company taxonomy, batch, locations, tags, `team_size` (must be cross-checked against founder status).
- **YC Work at a Startup (`workatastartup.com/companies/<slug>` Inertia `data-page` JSON):** Zero-auth JSON with complete open jobs, salary/equity bands, and founder bios! **Recovered live jobs on 12+ startups where `v4` had `0`**.
- **Dover Zero-Auth API (`app.dover.com/api/v1/careers-page-slug/<slug>` -> `careers-page/<uuid>/jobs` -> `inbound/application-portal-job/<id>`):** Note that Dover's `/api/v1/external/*` requires ATS Premium (`403`), whereas the public careers-page API returned all `3` Autostep jobs in `<0.5s` without auth!
- **11 Unauthenticated ATS Feeds:** Ashby, Greenhouse, Lever, Rippling, Dover, Workable, SmartRecruiters, Recruitee, BambooHR, Breezy, Pinpoint.
- **SEC EDGAR EFTS (`efts.sec.gov/LATEST/search-index` + `primary_doc.xml`):** Public domain (`10 req/s`, declared `User-Agent`). **Critical Empirical Discovery:** Naive name matching causes severe collisions (`Autumn Lane Diversified Strategies LP $139.3M`, `Render Capital Fund 2 $25M`, `Sunflower Labs Inc. $14.9M`, `Vector Legal Method Inc. 2017`). Must filter `file_date >= year_founded - 1`, exclude `LP/Fund/Capital`, and check `relatedPersonsList` founder last names (`Ploy, Inc. 2026-06-24 $26,571,989` verified cleanly!).
- **GitHub Public API (`60 req/hr` unauthenticated / `5,000 req/hr` free token) & HN Algolia (`hn.algolia.com/api/v1/search`):** Clean OSS & Launch HN corroboration.

---

## 2. Direct Answers to All 11 Questions

### Q1. Can external URL-to-Markdown APIs replace `Crawl4AI`, Playwright, or browser crawlers?
**Yes — when paired with deterministic `<a href>` / JSON-LD pre-extraction and official ATS/WaaS/Dover JSON feeds.**  
In our live 12-page test, static `httpx` captured `70.4%` of facts (`0/3` on Dover SPA, `1/2` on WaaS), whereas the keyless external cascade (`markdown.new` -> `api.context.dev/v1/web/scrape` -> `api.firecrawl.dev/v2/scrape`) achieved **`12/12` HTTP 200** and **`85.2%` (`23/27`)** fact recall on Firecrawl / **`81.5%`** on Context.dev, rendering Dover and WaaS SPAs with **zero local Chromium RAM (`~538 MB` saved)** and **zero browser maintenance**. We only ever need a local headless browser if a target deploys strict Cloudflare Turnstile/login walls that even `api.firecrawl.dev` and `api.context.dev` cannot bypass.

### Q2. Best free web search, crawling, URL-to-Markdown, and extraction tools (including zero-key options)?
- **Zero-Key Search:** **`Context.dev` Search (`94.4%` recall)** + **`Exa MCP` `web_search_exa` (`88.9%` recall, `0.20s` avg)**, with `Firecrawl` search as fallback. (Avoid `DuckDuckGo HTML` on cloud servers — `0/8` `HTTP 202` blocks.)
- **Zero-Key URL-to-Markdown:** Fast static HTML (`<a href>`, JSON-LD, Inertia `data-page`) -> **`markdown.new`** (`1.1s`, `500/day/IP`) -> **`api.context.dev/v1/web/scrape`** (`2.0s`, `81.5%`) -> **`api.firecrawl.dev/v2/scrape`** (`4.1s`, `85.2%` JS SPA fallback). Use `r.jina.ai` (`20 RPM`) only as non-commercial backup due to `CC-BY-NC` token licensing.
- **Zero-Key Structured Feeds:** `Dover` public careers-page API, `WaaS` Inertia `data-page` JSON, `Ashby`/`Greenhouse`/`Lever`/`Rippling` JSON APIs, `api.ycombinator.com`, `SEC EDGAR EFTS`, `HN Algolia`.

### Q3. Are free API keys worth using anywhere vs zero-key solutions?
**Yes, for production throughput and LLM reliability — zero-key alone hits hard ceilings at scale:**
1. **LLMs:** Keyless anonymous gateways failed catastrophically under batch load in our tests: `api.llm7.io` returned **`429 Too Many Requests` on 4/4 free models** (`gemma4:31b`, `gpt-oss:20b`, `minimax-m2.7`, `mistral-nemo`), and `text.pollinations.ai/openai` (`openai-fast`) failed **`16/20` (`80%`) calls** even with `7s` spacing due to strict IP cooldowns. Free-tier API keys (no credit card: **Google AI Studio**, **Groq**, **OpenRouter `:free`**, **Cohere**) solve this cleanly.
2. **Search & Scraping Scale:** Zero-key `markdown.new` caps at `500 req/day/IP`; free no-card keys on **Exa** (`$10/mo` + `$10` bonus), **Context.dev** (`1,000` credits/mo), **Firecrawl** (`1,000` credits/mo), and **TinyFish** (`1,000/day` fetch) eliminate anonymous shared-IP rate-limit collisions.
3. **GitHub API:** Increases limit from `60 req/hr` to `5,000 req/hr`.

### Q4. How did different LLM sizes perform on identical data/tasks? What is the minimum viable model size?
Tested identically across **20 grounded tasks** (`A`: enrichment/pricing/funding + abstention, `B`: founder status/LinkedIn, `C`: native job extraction, `D`: ATS ownership gate) in `/home/user/startup-jobs-v5-exp/benchmarks/bench_llms.py`:

| Model / Tier | Valid JSON | Overall Acc | Hallucination Rate | Avg Latency | Task Breakdown (`A` / `B` / `C` / `D`) | Verdict |
|---|---:|---:|---:|---:|---|---|
| **`local_qwen2.5_0.5b` (Q4_K_M, 469 MB)** | 95.0% | 25.0% | **20.0%** | 4.49s | `0/6` / `4/6` / `0/4` / `1/4` | **FAIL** — returned lists instead of dicts, invented jobs, rubber-stamped `3/3` false-positive ATS boards |
| **`local_qwen3_0.6b_reasoning` (Q4_K_M, 379 MB)** | 40.0% | 10.0% | 5.0% | 26.1s | `1/6` / `1/6` / `0/4` / `0/4` | **FAIL** — unbounded `<think>` loops hit 120s CPU timeouts |
| **`local_qwen2.5_1.5b` (Q3_K_M, 882 MB)** | **100.0%** | **65.0%–70.0%*** | **0.0%** | 9.45s | `1–2/6` / `5/6` / **`4/4`** / `3/4` | **Minimum viable local extractor** for native job parsing (`4/4`) & ATS gating (`3/4`); still biased on business-model enums & weak on multi-clause founder negation (`6/38` false departures in full run) |
| **`hosted_pollinations_openai_fast` (`gpt-6-luna-classic`, keyless)** | 20.0% | 10.0% (2/4 responded) | 5.0% | 1.27s | `0/6` / `0/6` / `1/4` / `1/4` | **UNRELIABLE keyless** (`80%` HTTP 429/error rate); missed `Shibo Zhou` departure when it did reply |
| **`v4_baseline` (Gemini 3.x Flash-Lite / Nemotron-550B / Muse)** | N/A | **4/20 hiring, 8/20 funded** | High (broken inputs) | N/A | Missing ATS/Dover/WaaS/Search | **Proves garbage-in/garbage-out:** large `550B`/Gemini models still failed on `v4` because the retrieval/evidence layer was blind! |

*\*Note: On `A3_vectorlegal`, both `0.5B` and `1.5B` extracted `$5,815,000` (`$5.19M` Seed + `$625K` prior YC) verbatim from Exa Financials (`14/20 = 70.0%` for `1.5B`).*

**Empirical Minimum Viable Model Size:**
- **For JSON structuring, native-careers job parsing, and simple ATS ownership:** **`1.5B`** (`Qwen2.5-1.5B-Instruct`) is the minimum viable local model (`0.5B` and `0.6B-thinking` fail catastrophically).
- **For multi-clause contradiction reasoning (`is_current` vs `"Former YC Lawyer"`, `"Co-founder & President"` vs `"CEO"`):** **`1.5B` is NOT sufficient** (`6/38` false departures in our independent audit). Minimum reliable threshold is **`>=7B–32B+`** (or free-key hosted `70B` / `Gemini Flash`) triggered **selectively** only when search snippets contain a conflicting employer signal.

### Q5. Which pipeline responsibilities should be deterministic code vs LLM?
- **100% Deterministic (Zero LLM):**
  1. HTTP/Markdown cascade, `<a href>` discovery, JSON-LD, WaaS Inertia JSON, Dover/ATS APIs.
  2. **ATS Anti-Collision Ownership Gate** (own-site link, domain-in-payload, handle-slug match, or `>=2` WaaS job title overlap — zero LLM needed, `28/28` false positives blocked).
  3. **Salary & Funding Normalization + SEC EDGAR Form D Gate** (regex bounds, `file_date >= year_founded - 1`, LP/Fund exclusion, `relatedPersonsList` check).
  4. **Pricing Cues** (`$XX/mo`, `$1-fee marketplace`, `$5,999` hardware, `Book a demo`).
  5. **Social/Avatar/Logo Hygiene** (rejecting `X-Amz-Signature` S3 URLs, search-anchored LinkedIn matching, logo checks).
- **Targeted LLM Only:**
  1. **Native-website unstructured careers parsing** (`gru.space`, `frontier.site`, `operonsolutions.com`, `oxus-ai.com`, `colony.tech`) — `1.5B` scored `4/4 (100%)`.
  2. **Conditional contradiction/departure verification** (only when founder snippets mention an external employer — requires `>=7B–70B` free-key model).
  3. **Qualitative taxonomy / differentiation synthesis** (`what_sets_it_apart`, `target_customer`).

### Q6. Which `v4` components were over-engineered or unnecessary?
1. **Heavy headless browser crawlers (`Crawl4AI` / local Playwright):** Replaced completely by official JSON APIs + keyless `markdown.new` / `context.dev` / `firecrawl` cascade (`0 MB` Chromium, `0` browser crashes).
2. **`ats_review_queue` fuzzy slug probing without domain proof:** Produced `5/5` false positives in `v4`; replacing blind slug probing with website/search discovery + strict deterministic ownership verification eliminated all `5` false positives without human review queues.
3. **LLM-per-startup full-profile guessing (`v4` LLM agents inventing funding/pricing/LinkedIns):** Replaced by deterministic parsers + search-grounded quotes, cutting LLM calls by >70% while doubling funding coverage (`8 -> 16`) and more than tripling jobs (`15 -> 47`).

### Q7. How did the experimental `v5` pipeline perform on the 20-startup dataset (accuracy, completeness, jobs, salaries, funding, identity)?
Across the **20 audited startups**:
- **Jobs & ATS Coverage:** Jumped from **`4/20` startups (`15` jobs)** to **`20/20` startups (`47` real jobs)** — adding **Dover** (`autostep.ai`: 3), **WaaS Inertia** (12+ startups), **Sunflower Ashby** (`sunflower-sober`: 2), and **Native Careers** (`frontier.site` `$90k–$250k`, `oxus-ai.com` `$150k–$250k`, `colony.tech`, `catchbackcards.com`).
- **Funding Coverage:** Jumped from **`8/20`** to **`16/20`** (`12` primary/press verified incl. Vector Legal `$5.19M`, Sunflower `$10M`, Waddle Labs `$19M`, CatchBack `$7.8M/$8M`, Ploy `$27M` + SEC Form D `$26.57M`, plus `4` Tier-4 aggregator `$500k–$600k` estimates clearly flagged as `aggregator_estimate`).
- **Identity & Hygiene:** `35/38` LinkedIns search-verified (`5` corrected incl. `oxus-ai.com` `Janet Liu` -> `liujanet8`, `Melinda Liu` -> `melinda-314-liu`, `Miso Labs` `Aoden Teo` CEO / `Cassidy Dalva` President); `0/38` expiring S3 avatars (`v4` had `7`); `20/20` verified logos; `0` ATS false positives.

### Q8. What gaps, failure modes, or limitations still exist in `v5`?
1. **Founder Departure Reasoning on `1.5B`:** `local_qwen2.5_1.5b` still flagged `6` active founders as `DEPARTED` due to prior-job phrasing (`"Former..."`) — **must** gate `is_current=false` behind either a free-key `>=7B–70B` verifier or explicit `joined <NewCompany>` evidence.
2. **Tier-4 Funding Estimates vs Missing Primary Announcements:** `voltairlabs.com` (`$2.5M` in deeper press) and `generalastro.com` (`$600k` Planet Ventures) were missed when exact dollar figures weren't in top-4 search snippets, while `gru.space`/`humwork.ai`/`os3robotics.com`/`oxus-ai.com` relied on `Tier-4` aggregator `$500k–$600k` numbers (must remain labeled `aggregator_estimate`, never `verified_primary`).
3. **Anonymous Rate Limits:** Running >100 startups/day on keyless `markdown.new` (`500/day/IP`) or `r.jina.ai` (`20 RPM`) requires free API keys on `Context.dev`/`Firecrawl`/`Exa` and a free-key LLM (`Groq`/`Google AI Studio`/`OpenRouter :free`).

### Q9. Recommended final minimal, practical, free `v5` production stack
- **HTTP & Extraction:** `httpx` + `beautifulsoup4` + `pydantic` (deterministic core) -> `markdown.new` -> `api.context.dev/v1/web/scrape` -> `api.firecrawl.dev/v2/scrape` (free keys, no card). **No Playwright / Crawl4AI.**
- **Search & Public APIs:** `Exa MCP / API` + `Context.dev Search` (free keys) + `YC API` + `WaaS Inertia` + `Dover/Ashby/Greenhouse/Lever/Rippling` + `SEC EDGAR EFTS` + `GitHub API` (free token) + `HN Algolia`.
- **LLM Layer:** **Deterministic-first** for numbers/URLs/ATS gating; **1 free-key hosted `7B–70B` tier** (`Groq Llama-3.3-70B` / `Google AI Studio Gemini 2.5 Flash` / `OpenRouter :free`) **or local `Qwen2.5-3B/7B` (if >=4 GB RAM)** ONLY for native job parsing, contradiction verification, and summary fields.

### Q10. What should `v5` do when information is unavailable or unverified?
**Preserve `null` / `"unknown"` with an explicit `verification_status` (`verified_primary` | `aggregator_estimate` | `unverified` | `missing`) and evidence URL/quote.** Never synthesize missing salaries, never promote unverified ATS slug collisions, never backfill YC `$500k` deals as verified Seed rounds without labeling `aggregator_estimate`, and never attach unverified LinkedIn profiles or expiring S3 URLs.

### Q11. Does the proposed `v5` design actually solve the `v4` audit problems, and what evidence proves it?
**Yes — proven empirically on the exact `v4` audit dataset:**
- `RC-01` (Missing Dover/WaaS/native jobs): **Solved** (`4/20 -> 20/20` hiring startups, `15 -> 47` jobs).
- `RC-02` (ATS false positives): **Solved** (`5` collisions -> `0`, `28` false candidates rejected).
- `RC-03` (Single-page blindness): **Solved** (homepage + `/careers` + `/pricing` + `/about` + `/blog` cascade found salaries & `$5,999` / `$89/mo` pricing).
- `RC-04` (Missing external funding corroboration): **Solved** (`8 -> 16` funded startups; `$5.19M`, `$10M`, `$19M` recovered).
- `RC-05` & `RC-08` (Broken LinkedIn & expiring S3 avatars): **Solved** (`5` LinkedIns corrected, `7 -> 0` S3 signed avatars, Clearbit replaced).
- **Remaining gap proven honestly:** `1.5B` local LLMs are not yet trustworthy for founder departure contradiction checks (`6` false positives), confirming the need for a free-key `>=7B–70B` verifier on that single conditional gate.

---

## Artifacts Created in Isolated Sandbox (`/home/user/startup-jobs-v5-exp/`)
- `benchmarks/bench_extractors.py` & `benchmarks/extractor_results.json` — 8 extractors × 12 real startup pages
- `benchmarks/bench_search.py` & `benchmarks/search_results.json` — 5 search providers × 8 audit queries
- `benchmarks/bench_llms.py` & `benchmarks/llm_benchmark_results.json` — `0.5B` vs `0.6B-reasoning` vs `1.5B` vs keyless `gpt-6-luna-classic` across 20 grounded tasks
- `sources/{web_fetcher,public_apis,search_corroborator}.py` & `extractors/deterministic.py`
- `pipeline/{collect_evidence,run_v5_simulation}.py` & `data/{v4_baseline,collected_evidence_20,v5_simulation_output_20}.json`
- `audit/independent_audit.py` & `audit/v5_independent_audit_report.json`
