# Startup Jobs Intelligence — v5.4

Deterministic-first, data-quality-gated intelligence pipeline tracking Y Combinator startups, verified job boards (`Ashby`, `Greenhouse`, `Lever`, `Rippling`, `Dover`, `Workable`, `Gem`, `WaaS`, and native `/careers`), founder verification, and funding provenance.

**Full History, Benchmarks & Roadmap (`v0 -> v5.4`):** [`docs/V0_TO_V5_MASTER_CHRONICLE_AND_ROADMAP.md`](docs/V0_TO_V5_MASTER_CHRONICLE_AND_ROADMAP.md)

---

## Architecture Highlights (`v5.4`)
- **System 1 (`scripts/stress_test.py` / `01_discover_daily_v5.yml`):** `500` companies/day (`~2.9 min` at `172/min`), `91.6%` resolved deterministically at `$0`, `TinyFish` + `Jina` fallback (zero `context.dev`), 8-dimension Quality Gate (`quality/quality_gate.py`), and monotonic `safe_merge_production_record()` preventing verified-data downgrades.
- **System 2 (`scripts/refresh_due_v5.py` / `02_refresh_due_v5.yml`):** 4-tier refresh engine (`ats_daily` -> `native_stale` -> `quarantine_retry` exponential backoff -> `parked_dead`), `plan_job_transitions()` outage freeze, and 30-day log pruning (`3.74 ms` indexed selection across `15,000` records).
- **Cloudflare R2 Audit Archive (`archive/audit_archiver.py`):** Every `QUARANTINED` or `REJECTED` company writes a 27-field JSON-Schema-validated, SHA-256-checksummed, secret/PII-scrubbed audit record to Cloudflare R2 (`10 GB` free, `$0` egress) with atomic writes and durable retry queue.
- **Anti-Flooding Telegram Review (`archive/telegram_reviewer.py`):** Priority alerts (`<=8`), 1 grouped digest, 1 daily summary (or 1 daily `.zip` bundle), completely decoupled from archival.

## Quickstart
```bash
pip install -r requirements.txt
cp .env.example .env  # Populate your R2, Telegram, TinyFish, Supabase secrets

# Run full 46-test suite (including 20 failure-injection scenarios)
pytest -v tests/

# Run System 1 (500 startups/day)
python3 scripts/stress_test.py --sizes 500 --workers 10 --exa-limit-companies 40

# Run System 2 (Tiered refresh + 30-day log pruning)
python3 scripts/refresh_due_v5.py --jobs-limit 400 --stale-limit 75 --quarantine-limit 50 --prune-days 30

# Verify audit archive schema & SHA-256 integrity
python3 scripts/archive_audit.py
```

## Key Documentation
- [`docs/V0_TO_V5_MASTER_CHRONICLE_AND_ROADMAP.md`](docs/V0_TO_V5_MASTER_CHRONICLE_AND_ROADMAP.md)
- [`docs/V5_PRODUCTION_CAPACITY.md`](docs/V5_PRODUCTION_CAPACITY.md)
- [`docs/V5_QUARANTINE_ARCHITECTURE.md`](docs/V5_QUARANTINE_ARCHITECTURE.md)
- [`docs/V5_OPERATIONAL_RUNBOOK.md`](docs/V5_OPERATIONAL_RUNBOOK.md)
- [`reports/V5_PRODUCTION_READINESS_REPORT.md`](reports/V5_PRODUCTION_READINESS_REPORT.md)
- [`reports/V5_SYSTEM1_500_AND_SYSTEM2_15K_VERIFICATION.md`](reports/V5_SYSTEM1_500_AND_SYSTEM2_15K_VERIFICATION.md)
