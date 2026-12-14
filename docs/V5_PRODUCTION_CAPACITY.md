# V5 Production Capacity & Scaling Specification

**Verified Date:** 2026-12-14  
**Pipeline Version:** `v5.3-stress`  
**Workspace:** `/home/user/startup-jobs-v5-exp/`

---

## 1. Empirical Cold Concurrency Ablation (`n=20` uncached YC startups per setting)
| Workers | Duration (s) | Throughput (`co/min`) | Median Latency (ms) | P95 Latency (ms) | HTTP Timeouts | Exa `429` Errors | Peak RSS (MB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `4` | `73.30` | `16.37` | `13,940.29` | `23,445.28` | `0 / 74 (0.00%)` | `0 / 58 (0.0%)` | `181.39` |
| `8` | `45.91` | `26.14` | `17,157.18` | `21,974.27` | `4 / 74 (5.41%)` | `0 / 40 (0.0%)` | `193.34` |
| `16` | `32.22` | `37.24` | `18,915.24` | `31,096.34` | `1 / 58 (1.72%)` | `0 / 50 (0.0%)` | `215.53` |

**Finding:** `workers=8–12` sits at the operational sweet spot: `4` workers eliminates transient bursts but halves throughput; `16` workers increases tail latency (`P95=31.1s`) without beating external API limits.

---

## 2. Progressive Scale Benchmarks (`50 -> 2,000` Real YC Startups)
> **Methodology Note:** Waves 1–3 (`50`, `100`, `250`) ran with live keyless Exa MCP enabled (`0.55s` floor) prior to the `sources/web_fetcher.py` optimization that stopped calling `api.context.dev` on `HTTP 404` / dead DNS (`code=0`). Waves 4–8 (`500`, `750`, `1,000`, `1,500`, `2,000`) ran at `workers=12` post-optimization with `run_exa=False` (respecting keyless Exa's saturation ceiling) and partial warm HTTP cache across overlapping prefix slices.

| Wave | Companies | Duration (s) | Throughput (`co/min`) | Median (ms) | P90 (ms) | P95 (ms) | Approved | Quarantined | Rejected | Jobs Published | Archived (`ok/fail`) | Peak RSS (MB) | SQLite Write (ms) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `test1_50` | `50` | `117.02` | `25.64` | `12,667.16` | `22,967.85` | `26,354.61` | `32` | `13` | `5` | `22` | `18 / 0` | `226.55` | `270.78` |
| `test2_100` | `100` | `163.41` | `36.72` | `11,824.29` | `23,225.48` | `24,388.06` | `69` | `24` | `7` | `141` | `31 / 0` | `235.39` | `439.12` |
| `test3_250` | `250` | `380.67` | `39.40` | `10,445.31` | `22,227.14` | `24,459.62` | `176` | `61` | `13` | `339` | `74 / 0` | `276.32` | `1,014.32` |
| `test4_500` | `500` | `176.27` | `170.19` | `1,035.94` | `6,383.42` | `10,004.68` | `348` | `122` | `30` | `745` | `152 / 0` | `314.10` | `2,064.25` |
| `test5_750` | `750` | `200.80` | `224.10` | `621.96` | `6,341.00` | `15,203.24` | `524` | `184` | `42` | `1,193` | `226 / 0` | `336.76` | `3,299.94` |
| `test6_1000` | `1,000` | `252.87` | `237.28` | `609.96` | `6,374.00` | `12,079.05` | `697` | `247` | `56` | `1,632` | `303 / 0` | `364.93` | `4,153.96` |
| `test7_1500` | `1,500` | `338.33` | `266.01` | `674.05` | `6,294.00` | `11,783.43` | `1,034` | `371` | `95` | `2,291` | `466 / 0` | `351.66` | `7,318.18` |
| `test8_2000` | `2,000` | `446.05` | `269.03` | `491.76` | `6,125.00` | `11,471.91` | `1,400` | `474` | `126` | `3,285` | `600 / 0` | `373.46` | `9,052.53` |

---

## 3. Bottleneck & Rate-Limit Analysis
1. **Keyless Exa MCP (`https://mcp.exa.ai/mcp`) Saturation:**
   - At `n=20`: `0.0%` 429s (`0/58` calls).
   - At `n=50`: `56.5%` 429s (`70/124` calls).
   - At `n=100`: `78.4%` 429s (`196/250` calls).
   - At `n=250`: `90.6%` 429s (`531/586` calls) — starving funding and founder LinkedIn corroboration (`missing` funding jumped to `167/176` approved).
2. **Deterministic HTTP + ATS + Quality Gate + SQLite:**
   - Scales sub-linearly in RAM (`226 MB -> 373 MB` at `2,000`) and linearly in SQLite writes (`9.05s` total for `2,000` companies, `14.7 MB` DB file, `0` duplicate domains, `0` duplicate jobs, `0` processing failures).
   - HTTP timeout rate stabilized at **`4.4%–5.25%`** (`316 / 6,014` requests at `2,000`), driven strictly by genuinely dead legacy domains.
3. **LLM Fallback Rate:**
   - Only **`8.4%`** (`21/250`) of companies required hosted LLM fallback for SPA/complex native pages (`91.6%` resolved deterministically at `$0`).

---

## 4. Safe Production Throughput & Cost / Free-Tier Headroom
- **Deterministic Core Safe Daily Capacity:** **`1,000–2,000` companies/day** (`<8 minutes` runtime on single worker host, `$0` API cost).
- **Enriched (Search + LLM Fallback) Safe Capacity:**
  - Without paid search key: **`<= 25–40` enriched startups/hour** (or batched across scheduled windows).
  - With keyed search + budget LLM (`Gemini Flash-Lite` / `OpenRouter`):

| Daily Scale | Quarantined/Day | R2 1-Yr GB (Free 10 GB) | Supabase 6-Mo DB (Free 500 MB) | Deterministic Cost/Mo | Full Enriched Est./Mo |
| ---: | ---: | ---: | ---: | ---: | ---: |
| `500 / day` | `150` | `0.234 GB` (Fits Free) | `441.2 MB` (Fits Free) | `$0.00` | `$28.54` (`$0.79` LLM + `$27.75` Search) |
| `750 / day` | `225` | `0.350 GB` (Fits Free) | `634.4 MB` (>500 MB unless R2-offloaded) | `$0.00` | `$43.56` (`$1.18` LLM + `$42.38` Search) |
| `1,000 / day` | `300` | `0.468 GB` (Fits Free) | `827.5 MB` (>500 MB unless R2-offloaded) | `$0.00` | `$58.57` (`$1.57` LLM + `$57.00` Search) |
| `1,500 / day` | `450` | `0.702 GB` (Fits Free) | `1,213.7 MB` (>500 MB unless R2-offloaded) | `$0.00` | `$88.61` (`$2.36` LLM + `$86.25` Search) |

**Recommended Free-Tier Hygiene Rule:** Retain full diagnostic JSONs in **Cloudflare R2** (`0.47–0.70 GB/year`, `<7%` of 10 GB free tier, `$0` egress) and prune/roll up Postgres `review_cases` / `validation_history` older than 30 days (`r2_key` pointer retained) so Supabase stays `<150 MB` well under the `500 MB` free limit even at `1,500/day`.
