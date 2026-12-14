# V5 Quarantine, Rejection & Complete Audit Archival Architecture

**Pipeline Version:** `v5.3-stress`  
**Implementation:** `quality/quality_gate.py`, `quality/staging_store.py`, `archive/audit_archiver.py`, `archive/telegram_reviewer.py`, `sql/v5_quality_quarantine_schema.sql`

---

## 1. End-to-End Decision & Isolation Flow
1. **Deterministic Extraction & Source Verification:** Fetches YC metadata, WaaS company profile, homepage + `/careers`/`/jobs`/`/pricing`, and verifies ATS ownership (`Ashby`, `Greenhouse`, `Lever`, `Rippling`, `Dover`, `Workable`, `Gem`, etc.).
2. **Central 8-Dimension Quality Gate (`quality/quality_gate.py`):**
   - Scores identity, site liveness, careers intent, ATS ownership, job cleanliness, salary validity, founder LinkedIn corroboration, and funding provenance.
   - Distinguishes **`MISSING`** (clean abstention — never penalized as invalid) from **`INVALID`**, **`STALE`**, and **`NEEDS_REVIEW`**.
   - Routes every company to:
     - `APPROVED` -> Upserted to production staging (`companies`, `jobs`, `founders`, `funding_events`) ONLY via `safe_merge_production_record()` (never downgrades verified fields with weaker/contradictory scrapes).
     - `QUARANTINED` -> Withheld from production; written to `quarantined_companies`, `review_cases`, AND external audit archive.
     - `REJECTED` -> Hard validation failure (e.g., missing/invalid root domain); written to `quarantined_companies` (`decision='REJECTED'`), `review_cases`, AND external audit archive.
   - Job-level & ATS-level rejections on otherwise `APPROVED` companies are logged into `quarantined_jobs` and `review_cases` without polluting published `jobs`.

---

## 2. Complete 27-Field External Audit Archive (`audit-archive/YYYY/MM/DD/{slug}_{run_id}.json`)
Every `QUARANTINED` or `REJECTED` company produces a self-contained, JSON-Schema-validated, SHA-256 checksummed JSON record containing:
1. `archive_id` (deterministic UUIDv5) & `checksum_sha256` (canonical SHA-256 over all non-checksum fields)
2. `original_yc_record` & `company_identity` & `company_status_and_batch`
3. `discovered_company_info`, `raw_source_urls`, `source_names_and_reliability`
4. `http_requests`, `redirect_chains_and_domain_changes`, `careers_page_evidence`
5. `ats_candidates_and_ownership`, `all_discovered_jobs`, `job_candidates_accepted_and_rejected`
6. `founder_info_and_linkedin_evidence`, `funding_info_and_provenance`
7. `quality_score_and_dimensions`, `quality_gate_decisions`, `reason_codes`, `human_explanations`
8. `api_errors_and_retries`, `diagnostic_stack_traces`
9. `processing_timestamps_and_duration`, `system_version_and_git_commit`, `extractor_and_validator_versions`
10. `raw_extracted_evidence`, `previous_attempts`, `reprocessing_history`, `eventually_approved`

### Security, Integrity & Durability Guarantees
- **Secret & PII Scrubbing:** Regex + key-aware scrubbing strips `sk-*`, `ghp_*`, JWTs, `X-Amz-Signature`, `X-Amz-Credential`, credential keys (`api_key`, `secret`, `token`, `password`), and raw personal email addresses before writing to disk or R2.
- **Atomic Write + Readback Verification:** Writes to `.json.tmp` -> `fsync()` -> `os.replace()` -> reads back from disk and re-runs `verify_archive_payload()` before appending `_archive_manifest.jsonl`.
- **Cloudflare R2 Zero-Dependency S3v4 Uploader:** Signs `PUT` + readback `GET` checksum verification; missing creds or upload failures never fail local archival — failed uploads enqueue atomically into `audit-archive/_retry_queue/{slug}_{run_id}.retry.json`.

---

## 3. Decoupled Telegram Operational Review (`archive/telegram_reviewer.py`)
- **Strict Decoupling:** Telegram outages, `429` rate limits, or missing `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` never block or fail pipeline execution or archival; failed deliveries persist in `audit-archive/_telegram_retry_queue/`.
- **Anti-Flooding Dispatch:** Sends at most `max_individual_per_run=8` priority alerts (novel ATS/redirect/non-repetitive cases with R2 link or attached JSON `<=45 KB`), collapses repetitive reasons into `1` grouped digest, and finishes with `1` daily summary (`<=10` messages per batch, throttled `<=18 msgs/min`).
- **Replay:** `TelegramReviewer.process_retry_queue()` drains pending notifications once connectivity/credentials are restored.
