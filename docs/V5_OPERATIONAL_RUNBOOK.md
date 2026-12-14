# V5 Operational Runbook

**Scope:** Daily execution, credential provisioning, retry queue recovery, audit verification, weekly review, and rollback procedures for `/home/user/startup-jobs-v5-exp/`.

---

## 1. Required Production Environment Variables
Never commit secrets or invent credentials. Configure these in GitHub Actions / deployment secrets before live cutover:
- **Cloudflare R2 (Audit Archive Offload):** `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, optional `R2_PUBLIC_BASE_URL` / `R2_ENDPOINT_URL`
- **Telegram Review Bot:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`
- **Optional LLM Fallback (8.4% SPA/complex pages):** `OPENROUTER_API_KEY` or `GEMINI_API_KEY`
- **Optional Keyed Search (required above ~40 companies/day for funding/LinkedIn):** `EXA_API_KEY` or `SERPER_API_KEY`
- **Isolated Staging Postgres (when promoting past local SQLite):** `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (pointed at `v5_staging` schema ONLY during shadow period)

---

## 2. Standard Commands
1. **Run Full Test & Failure-Injection Suite (`42` tests):**
   ```bash
   pytest -v /home/user/startup-jobs-v5-exp/tests/
   ```
2. **Run Progressive Benchmark / Daily Wave:**
   ```bash
   python3 /home/user/startup-jobs-v5-exp/scripts/stress_test.py --sizes 500 --workers 10 --exa-limit-companies 40
   ```
3. **Verify Archive Integrity (Schema + SHA-256 + Retry Queues):**
   ```bash
   python3 /home/user/startup-jobs-v5-exp/scripts/archive_audit.py
   ```
4. **Generate Daily Summary & 5 Charts:**
   ```bash
   python3 /home/user/startup-jobs-v5-exp/scripts/daily_report.py
   ```
5. **Run Weekly Review & Safe Reprocessing:**
   ```bash
   python3 /home/user/startup-jobs-v5-exp/scripts/weekly_review.py
   ```

---

## 3. Incident & Recovery Playbooks
- **R2 Upload Outage / Missing R2 Creds:**
  - Verify local files are intact via `scripts/archive_audit.py`.
  - Set `R2_*` env vars and run `process_r2_retry_queue()` to upload and checksum-verify all queued `.retry.json` items.
- **Telegram 429 / Bot Outage / Missing Creds:**
  - Confirm archival succeeded independently (`archive.failures == 0`).
  - Set `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID` and run `TelegramReviewer().process_retry_queue()`.
- **Exa MCP 429 Spike (`>10%` 429 rate):**
  - Lower `--exa-limit-companies` to `<= 25` per wave or enable a keyed search provider; deterministic core (`HTTP + ATS + WaaS`) continues uninterrupted.
- **Bad Quality Spike (`quarantine_rate > 40%` or `duplicate_jobs > 0`):**
  - Halt production merge (`v5_staging` stays isolated).
  - Inspect `reports/daily/YYYY-MM-DD/summary.json` and top `audit-archive/` files by `reason_codes`.
  - Fix root cause -> add regression test -> re-run `pytest` -> reprocess quarantined items only.
- **Rollback Procedure:**
  - Because `v5` staging is isolated from live production and `startup-jobs-v4/` remains untouched, rollback requires zero destructive SQL: pause `v5` cron, revert to `v4` read view if needed, and retain all `audit-archive/` & `quarantined_companies` rows for post-mortem.
