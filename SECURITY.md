# Security & Data Hygiene Policy (`v5.4`)

1. **Zero Committed Credentials:** Never commit `.env` files, API keys, service-role keys, R2 secrets, or Telegram bot tokens. All configuration loads from environment variables / GitHub Actions Secrets.
2. **Audit Archive Scrubbing (`archive/audit_archiver.py`):** Before writing local JSON or uploading to Cloudflare R2, regex + key-aware scrubbing strips `sk-*`, `ghp_*`, JWT tokens, `X-Amz-Signature`, `X-Amz-Credential`, credential keys, and personal email addresses.
3. **Avatar & URL Safety:** Expiring S3 signed YC Bookface avatar URLs (`X-Amz-Signature`) are rejected before storage (`0` S3 leaks verified across `2,000` companies).
4. **Integrity & Tamper Resistance:** All audit files are written atomically (`fsync` + `os.replace`) and verified via JSON Schema + canonical SHA-256 (`PUT` + `GET` readback verification on Cloudflare R2).
5. **Non-Destructive Isolation:** Production tables are never overwritten by weaker or contradictory scrapes (`safe_merge_production_record()`), and unverified/dead companies route to `quarantined_companies` + R2 audit archive rather than production.
