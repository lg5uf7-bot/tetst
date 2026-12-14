# V5 Daily Quality, Capacity & Cost Report — 2026-12-14

## 1. Progressive Scale Benchmark Summary (50 -> 2,000 Real YC Companies)
| Wave | Workers | Live Exa | Duration (s) | Throughput (/min) | Median (ms) | P95 (ms) | Approved | Quarantined | Rejected | Jobs Published | Archived | Peak RSS (MB) | SQLite Write (ms) | Exa 429s |
| --- | ---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| test1_50 (50) | 8 | Yes | 117.02 | 25.64 | 12667.16 | 26354.61 | 32 | 13 | 5 | 22 | 18/18 | 226.55 | 270.78 | 70/124 |
| test2_100 (100) | 8 | Yes | 163.41 | 36.72 | 11824.29 | 24388.06 | 69 | 24 | 7 | 141 | 31/31 | 235.39 | 439.12 | 196/250 |
| test3_250 (250) | 8 | Yes | 380.67 | 39.4 | 10445.31 | 24459.62 | 176 | 61 | 13 | 339 | 74/74 | 276.32 | 1014.32 | 531/586 |
| test4_500 (500) | 12 | No | 176.27 | 170.19 | 1035.94 | 10004.68 | 348 | 122 | 30 | 745 | 152/152 | 314.1 | 2064.25 | 0/0 |
| test5_750 (750) | 12 | No | 200.8 | 224.1 | 621.96 | 15203.24 | 524 | 184 | 42 | 1193 | 226/226 | 336.76 | 3299.94 | 0/0 |
| test6_1000 (1000) | 12 | No | 252.87 | 237.28 | 609.96 | 12079.05 | 697 | 247 | 56 | 1632 | 303/303 | 364.93 | 4153.96 | 0/0 |
| test7_1500 (1500) | 12 | No | 338.33 | 266.01 | 674.05 | 11783.43 | 1034 | 371 | 95 | 2291 | 466/466 | 351.66 | 7318.18 | 0/0 |
| test8_2000 (2000) | 12 | No | 446.05 | 269.03 | 491.76 | 11471.91 | 1400 | 474 | 126 | 3285 | 600/600 | 373.46 | 9052.53 | 0/0 |

## 2. Independent Dataset A & Dataset B Quality Validation (Separate)
- **Dataset A (50 Random YC):** Approved `37/50 (74.0%)`, Mean Score `88.69`, Bad Identity Caught `12/12`, Hiring Precision `100.0%`, Recall `85.7%`.
- **Dataset B (50 Difficult YC):** Approved `42/50 (84.0%)`, Mean Score `89.53`, Bad Identity Caught `6/6`, Hiring Precision `100.0%`, Recall `94.1%`.

## 3. Staging Integrity & Audit Archive Status
- `stress_test8_2000.sqlite` (`14.7 MB`): duplicate domains=`0`, duplicate job titles=`0`, S3 avatar leaks=`0`.
- `audit-archive/`: `1870` files (`8.29 MB`, avg `4.54 KB/record`), `100%` schema & SHA-256 verified.
- Telegram retry queue: `30` queued items (credentials intentionally unconfigured in sandbox; archival unaffected).

## 4. Cost & Free-Tier Projection (500 / 750 / 1,000 / 1,500 Companies/Day)
| Daily Volume | Quarantined/Day | R2 1-Yr GB (Free 10GB) | Supabase 6-Mo MB (Free 500MB) | Deterministic Cost/Mo | Full Enriched Est./Mo |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 500 | 150 | 0.234 GB | 441.2 MB | $0.00 | $28.54 |
| 750 | 225 | 0.35 GB | 634.4 MB | $0.00 | $43.56 |
| 1000 | 300 | 0.468 GB | 827.5 MB | $0.00 | $58.57 |
| 1500 | 450 | 0.702 GB | 1213.7 MB | $0.00 | $88.61 |
