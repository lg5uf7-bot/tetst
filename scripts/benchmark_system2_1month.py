"""1-Month / 15,000-Record System 2 Scale & Longevity Benchmark (Real ATS/Site Refreshes on 15k DB)."""
from __future__ import annotations

import json
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quality.staging_store import V5StagingStore
from scripts.refresh_due_v5 import run_system2_cycle

EXP_DIR = Path(__file__).resolve().parent.parent
SRC_DB = EXP_DIR / "data" / "stress_test8_2000.sqlite"
SCALE_DB = EXP_DIR / "data" / "system2_1month_15k.sqlite"
OUT_JSON = EXP_DIR / "reports" / "system2" / "system2_1month_15k_benchmark.json"


def build_15k_month_db() -> dict:
    if SCALE_DB.exists():
        SCALE_DB.unlink()
    store = V5StagingStore(SCALE_DB)
    src = sqlite3.connect(str(SRC_DB))
    src.row_factory = sqlite3.Row

    src_comps = [dict(r) for r in src.execute("SELECT * FROM companies").fetchall()]
    src_jobs = [dict(r) for r in src.execute("SELECT * FROM jobs").fetchall()]
    src_founders = [dict(r) for r in src.execute("SELECT * FROM founders").fetchall()]
    src_qcomps = [dict(r) for r in src.execute("SELECT * FROM quarantined_companies").fetchall()]
    src.close()

    jobs_by_dom = {}
    for j in src_jobs:
        jobs_by_dom.setdefault(j["company_domain"], []).append(j)
    founders_by_dom = {}
    for f in src_founders:
        founders_by_dom.setdefault(f["company_domain"], []).append(f)

    now = datetime.now(timezone.utc)
    t0 = time.time()

    # Keep Wave 0 (real 1,400 companies + 600 quarantined) as live-refreshable top slice (Day -1..-3),
    # and clone/shard Waves 1..9 across Days -35..-2 up to 15,000 total company rows (10,500 approved + 4,500 quarantined).
    comp_rows, job_rows, founder_rows, qcomp_rows, rc_rows, vh_rows = [], [], [], [], [], []

    # 10,500 approved across 7.5x of 1,400
    for wave in range(8):
        for c in src_comps:
            if len(comp_rows) >= 10_500:
                break
            dom = c["domain"] if wave == 0 else f"w{wave}-{c['domain']}"
            pl = json.loads(c["payload_json"])
            has_ats = bool(pl.get("ats_provider"))
            age_days = (wave * 4) + 1
            created_ts = (now - timedelta(days=age_days)).isoformat()
            # Only Wave 0 has live real domains/ATS slugs due right now; cloned shards are scheduled future/staggered
            r_tier = "ats_daily" if has_ats else "native_stale"
            next_ref = (now - timedelta(hours=2)).isoformat() if wave == 0 else (now + timedelta(days=5 + wave)).isoformat()
            comp_rows.append((
                dom, c["name"], c["payload_json"], "APPROVED", c["verification_status"],
                c["quality_score"], "v5.3-stress", 1, created_ts, r_tier, next_ref, "h", 0,
            ))
            vh_rows.append((str(uuid.uuid4()), dom, "v5.3-stress", None, "APPROVED", None, c["quality_score"], created_ts))
            for idx, j in enumerate(jobs_by_dom.get(c["domain"], [])[:3]):
                gid = j["global_id"] if wave == 0 else f"w{wave}:{j['global_id']}:{idx}"
                job_rows.append((gid, dom, j["title"], j["payload_json"], j["verification_status"], "v5.3-stress", 1, created_ts, "open", 0, "jh", None))
            for idx, f in enumerate(founders_by_dom.get(c["domain"], [])[:2]):
                fid = f["id"] if wave == 0 else f"w{wave}:{f['id']}:{idx}"
                founder_rows.append((fid, dom, f["full_name"], f["payload_json"], f["verification_status"], "v5.3-stress", created_ts))
            # ~2.5 review cases per company (~26k on approved + ~9k on quarantined = ~35k realistic 1-month log volume)
            for k in range(2):
                rc_rows.append((str(uuid.uuid4()), dom, "founder", "linkedin_url", "missing_evidence", "null", "null", "unverified_linkedin", "open", "v5.3-stress", created_ts, None))

    # 4,500 quarantined/rejected across 7.5x of 600
    for wave in range(8):
        for q in src_qcomps:
            if len(qcomp_rows) >= 4_500:
                break
            dom = q["company_domain"] if wave == 0 else f"w{wave}-{q['company_domain']}"
            age_days = (wave * 4) + 1
            created_ts = (now - timedelta(days=age_days)).isoformat()
            rc_list = json.loads(q["reason_codes_json"])
            is_dead = q["decision"] == "REJECTED" or any(r.startswith(("inactive_company", "acquired_company", "missing_or_invalid")) for r in rc_list)
            q_tier = "parked_dead" if is_dead else "quarantine_retry"
            q_next = "9999-12-31T00:00:00+00:00" if is_dead else ((now - timedelta(hours=2)).isoformat() if wave == 0 else (now + timedelta(days=7 + wave)).isoformat())
            qcomp_rows.append((
                str(uuid.uuid4()), dom, q["company_name"], f"day_{30 - age_days}", q["decision"],
                q["reason_codes_json"], q["proposed_payload_json"], q["raw_evidence_json"],
                "open", "v5.3-stress", created_ts, None, q_tier, q_next, 0,
            ))
            vh_rows.append((str(uuid.uuid4()), dom, "v5.3-stress", None, q["decision"], None, 40.0, created_ts))
            for k in range(2):
                rc_rows.append((str(uuid.uuid4()), dom, "company", "website_url", "unreachable", "null", "null", "dead_or_blocked_site", "open", "v5.3-stress", created_ts, None))

    store.conn.executemany(
        "INSERT OR IGNORE INTO companies (domain, name, payload_json, quality_decision, verification_status, quality_score, pipeline_version, revision, last_verified_at, refresh_tier, next_refresh_at, content_hash, consecutive_failures) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        comp_rows,
    )
    store.conn.executemany(
        "INSERT OR IGNORE INTO jobs (global_id, company_domain, title, payload_json, verification_status, pipeline_version, revision, last_verified_at, status, missed_runs_count, content_hash, closed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        job_rows,
    )
    store.conn.executemany(
        "INSERT OR IGNORE INTO founders (id, company_domain, full_name, payload_json, verification_status, pipeline_version, last_verified_at) VALUES (?,?,?,?,?,?,?)",
        founder_rows,
    )
    store.conn.executemany(
        "INSERT INTO quarantined_companies (id, company_domain, company_name, dataset_name, decision, reason_codes_json, proposed_payload_json, raw_evidence_json, resolution_status, pipeline_version, quarantined_at, reprocessed_at, refresh_tier, next_refresh_at, retry_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        qcomp_rows,
    )
    store.conn.executemany(
        "INSERT INTO review_cases VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        rc_rows,
    )
    store.conn.executemany(
        "INSERT INTO validation_history VALUES (?,?,?,?,?,?,?,?)",
        vh_rows,
    )
    store.conn.commit()
    counts = store.counts()
    store.close()
    return {
        "seed_seconds": round(time.time() - t0, 2),
        "db_size_before_prune_mb": round(SCALE_DB.stat().st_size / (1024 * 1024), 2),
        "counts_before_prune": counts,
    }


def main() -> None:
    prep = build_15k_month_db()
    # Execute live System 2 refresh cycle (400 due real ATS boards + 50 due real native stale + 30 due real quarantine retries + 30-day log pruning)
    rep = run_system2_cycle(
        SCALE_DB,
        jobs_limit=400,
        stale_limit=50,
        quarantine_limit=30,
        workers=10,
        prune_days=28,
        force_due=False,
        archive_failures=False,
    )
    # Verify index integrity & size after pruning
    conn = sqlite3.connect(str(SCALE_DB))
    tier_dist = dict(conn.execute("SELECT refresh_tier, COUNT(*) FROM companies GROUP BY refresh_tier").fetchall())
    q_tier_dist = dict(conn.execute("SELECT refresh_tier, COUNT(*) FROM quarantined_companies GROUP BY refresh_tier").fetchall())
    dup_dom = conn.execute("SELECT COUNT(*) FROM (SELECT domain FROM companies GROUP BY domain HAVING COUNT(*) > 1)").fetchone()[0]
    conn.close()

    final = {
        "simulation": "30_days_at_500_per_day_15000_company_evaluations",
        "prep": prep,
        "system2_live_refresh_on_15k_db": rep,
        "db_size_after_prune_mb": round(SCALE_DB.stat().st_size / (1024 * 1024), 2),
        "company_refresh_tiers": tier_dist,
        "quarantine_refresh_tiers": q_tier_dist,
        "duplicate_domains": int(dup_dom),
    }
    OUT_JSON.write_text(json.dumps(final, indent=2))
    print(json.dumps(final, indent=2))


if __name__ == "__main__":
    main()
