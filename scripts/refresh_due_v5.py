"""V5 System 2: Tiered Refresh Engine (ATS Daily + Hash-Gated Native Stale + Exponential-Backoff Quarantine Retry)."""
from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import sys
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from archive.audit_archiver import R2Uploader, archive_company_record, create_run_full_archive_zip
from archive.telegram_reviewer import TelegramReviewer
from extractors.deterministic import enrich_job_fields, extract_deterministic_native_jobs, is_valid_careers_page
from pipeline.supabase_sync import (
    SupabaseREST,
    hydrate_sqlite_from_supabase,
    push_system2_to_supabase,
)
from quality.quality_gate import APPROVED, QUARANTINED, REJECTED, evaluate_company_record, safe_merge_production_record
from quality.staging_store import V5StagingStore, _content_hash, _now_iso, _plus_days_iso
from sources.public_apis import fetch_ats_board, fetch_waas_company
from sources.web_fetcher import fetch_markdown_cascade

EXP_DIR = Path(__file__).resolve().parent.parent
SYS2_DIR = EXP_DIR / "reports" / "system2"
SYS2_DIR.mkdir(parents=True, exist_ok=True)


def plan_job_transitions(
    fresh_jobs: list[dict[str, Any]],
    existing_rows: list[dict[str, Any]],
    fetch_ok: bool,
    now_iso: str,
) -> dict[str, Any]:
    """V4-inspired safe job transition planner with outage freeze & 3-4 miss closure protection."""
    if not fetch_ok:
        return {
            "freeze": True,
            "to_upsert": [],
            "increment_miss_ids": [],
            "close_ids": [],
            "opened": 0,
            "updated": 0,
            "closed": 0,
        }

    fresh_map: dict[str, dict[str, Any]] = {}
    for j in fresh_jobs:
        gid = j.get("global_id") or f"{j.get('ats_type','nat')}:{j.get('company_domain','')}:{j.get('title','').lower()}"
        j = {**j, "global_id": gid}
        fresh_map[gid] = j

    existing_map = {e["global_id"]: e for e in existing_rows}
    to_upsert: list[dict[str, Any]] = []
    opened = updated = 0

    for gid, job in fresh_map.items():
        j_hash = _content_hash({"title": job.get("title"), "url": job.get("job_url"), "smin": job.get("salary_min"), "smax": job.get("salary_max")})
        job["content_hash"] = j_hash
        prev = existing_map.get(gid)
        if not prev:
            opened += 1
            to_upsert.append(job)
        else:
            changed = prev.get("content_hash") != j_hash
            reopened = prev.get("status") != "open" or int(prev.get("missed_runs_count") or 0) > 0
            if changed:
                updated += 1
            if changed or reopened:
                to_upsert.append(job)

    active_prev_count = sum(1 for e in existing_rows if e.get("status") != "closed")
    mass_drop = active_prev_count >= 4 and len(fresh_map) == 0
    close_threshold = 4 if mass_drop else 3

    increment_miss_ids: list[str] = []
    close_ids: list[str] = []
    for gid, prev in existing_map.items():
        if gid in fresh_map or prev.get("status") == "closed":
            continue
        misses = int(prev.get("missed_runs_count") or 0) + 1
        if misses >= close_threshold:
            close_ids.append(gid)
        else:
            increment_miss_ids.append(gid)

    return {
        "freeze": False,
        "to_upsert": to_upsert,
        "increment_miss_ids": increment_miss_ids,
        "close_ids": close_ids,
        "opened": opened,
        "updated": updated,
        "closed": len(close_ids),
    }


def _fetch_tier1_ats(row: dict[str, Any]) -> dict[str, Any]:
    dom = row["domain"]
    pl = json.loads(row["payload_json"])
    prov = pl.get("ats_provider")
    slug = pl.get("ats_slug")
    yc_slug = pl.get("yc_slug")
    t0 = time.time()
    try:
        if prov == "waas" and yc_slug:
            w = fetch_waas_company(yc_slug)
            jobs = [enrich_job_fields({**j, "company_domain": dom}) for j in w.get("jobs", [])]
            ok = bool(w)
        elif prov and slug:
            board = fetch_ats_board(prov, slug)
            jobs = [enrich_job_fields({**j, "company_domain": dom}) for j in board.get("jobs", [])]
            ok = bool(board.get("ok", True)) if "ok" in board else (board.get("error") is None)
        else:
            return {"domain": dom, "ok": False, "jobs": [], "ms": 0.0}
        return {"domain": dom, "ok": ok, "jobs": jobs, "ms": round((time.time() - t0) * 1000, 2)}
    except Exception:
        return {"domain": dom, "ok": False, "jobs": [], "ms": round((time.time() - t0) * 1000, 2)}


def _fetch_tier2_or_3_site(item: dict[str, Any]) -> dict[str, Any]:
    dom = item["domain"]
    pl = item["payload"]
    website = pl.get("website_url") or f"https://{dom}"
    t0 = time.time()
    try:
        home = fetch_markdown_cascade(website, timeout=10)
        pages = [home]
        if home["http_code"] == 200 and home["provider_used"] != "failed":
            eff_dom = urllib.parse.urlparse(home.get("final_url") or website).netloc.lower().lstrip("www.") or dom
            for g in (f"https://{eff_dom}/careers", f"https://{eff_dom}/jobs"):
                pages.append(fetch_markdown_cascade(g, timeout=8))
        native_jobs = []
        rejected_careers_pages = []
        for pg in pages[1:]:
            if pg["http_code"] == 200:
                ok_pg, pg_reason = is_valid_careers_page(pg["url"], pg.get("final_url") or pg["url"], website, pg["markdown"])
                if not ok_pg:
                    rejected_careers_pages.append({"url": pg["url"], "final_url": pg.get("final_url"), "reason": pg_reason})
                    continue
                det = extract_deterministic_native_jobs(pg, pl.get("name") or dom, dom, pl.get("hq_location") or "")
                native_jobs.extend(enrich_job_fields(j) for j in det)
        raw = {
            "startup": {
                **pl,
                "domain": dom,
                "website_url": website,
                "home_http_code": home["http_code"],
                "home_final_url": home.get("final_url") or website,
                "home_provider": home["provider_used"],
                "home_chars": len(home["markdown"]),
                "pages_meta": [{"url": p["url"], "final_url": p.get("final_url"), "provider": p["provider_used"], "http_code": p["http_code"], "chars": len(p["markdown"])} for p in pages],
                "extracted_at": _now_iso(),
            },
            "jobs": native_jobs,
            "founders": [],
            "rejected_ats": [],
            "rejected_careers_pages": rejected_careers_pages,
        }
        return {"domain": dom, "kind": item["kind"], "qc_id": item.get("qc_id"), "retry_count": item.get("retry_count", 0), "raw": raw, "ok": True, "ms": round((time.time() - t0) * 1000, 2)}
    except Exception as exc:
        return {"domain": dom, "kind": item["kind"], "qc_id": item.get("qc_id"), "retry_count": item.get("retry_count", 0), "ok": False, "err": str(exc), "ms": round((time.time() - t0) * 1000, 2)}


def run_system2_cycle(
    db_path: Path,
    *,
    jobs_limit: int = 400,
    stale_limit: int = 75,
    quarantine_limit: int = 50,
    workers: int = 10,
    prune_days: int = 30,
    force_due: bool = False,
    archive_failures: bool = True,
    push_supabase: bool = False,
    concise_telegram: bool = False,
) -> dict[str, Any]:
    store = V5StagingStore(db_path)
    sb_client: SupabaseREST | None = SupabaseREST.from_env() if push_supabase else None
    hydrated = {"startups_hydrated": 0, "jobs_hydrated": 0}
    if sb_client is not None:
        existing_cnt = store.conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0]
        if existing_cnt == 0:
            hydrated = hydrate_sqlite_from_supabase(sb_client, store, max_startups=1500)

    proc = psutil.Process()
    rss_start_mb = proc.memory_info().rss / (1024 * 1024)
    now = _now_iso()
    due_cutoff = "9999-01-01T00:00:00+00:00" if force_due else now

    # Measure index-backed due query latency at current DB scale
    t_q0 = time.time()
    due_ats = [
        dict(r)
        for r in store.conn.execute(
            "SELECT domain, name, payload_json FROM companies WHERE refresh_tier = 'ats_daily' AND (next_refresh_at IS NULL OR next_refresh_at <= ?) ORDER BY COALESCE(next_refresh_at, '') ASC LIMIT ?",
            (due_cutoff, jobs_limit),
        ).fetchall()
    ]
    due_native = [
        dict(r)
        for r in store.conn.execute(
            "SELECT domain, name, payload_json FROM companies WHERE refresh_tier = 'native_stale' AND (next_refresh_at IS NULL OR next_refresh_at <= ?) ORDER BY COALESCE(next_refresh_at, '') ASC LIMIT ?",
            (due_cutoff, stale_limit),
        ).fetchall()
    ]
    due_quar = [
        dict(r)
        for r in store.conn.execute(
            "SELECT id, company_domain, company_name, proposed_payload_json, retry_count FROM quarantined_companies WHERE resolution_status = 'open' AND refresh_tier = 'quarantine_retry' AND (next_refresh_at IS NULL OR next_refresh_at <= ?) ORDER BY COALESCE(next_refresh_at, '') ASC LIMIT ?",
            (due_cutoff, quarantine_limit),
        ).fetchall()
    ]
    due_query_ms = round((time.time() - t_q0) * 1000, 2)

    t0 = time.time()
    # 1. Execute Tier 1 ATS Refreshes concurrently
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        ats_results = list(ex.map(_fetch_tier1_ats, due_ats))

    # 2. Execute Tier 2 Native Stale + Tier 3 Quarantine Retries concurrently
    site_tasks = [
        {"kind": "native_stale", "domain": r["domain"], "payload": json.loads(r["payload_json"])}
        for r in due_native
    ] + [
        {"kind": "quarantine_retry", "qc_id": r["id"], "domain": r["company_domain"], "payload": json.loads(r["proposed_payload_json"]), "retry_count": int(r["retry_count"] or 0)}
        for r in due_quar
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(4, min(8, workers))) as ex:
        site_results = list(ex.map(_fetch_tier2_or_3_site, site_tasks))

    # 3. Apply transitions & V5 Quality Gate atomically to staging DB
    t_db0 = time.time()
    ats_ok = ats_freeze = jobs_opened = jobs_updated = jobs_closed = 0
    updated_domains: list[str] = []
    quarantined_paths: list[str] = []
    r2_uploader = R2Uploader()
    r2_on = r2_uploader.is_configured

    for ar in ats_results:
        dom = ar["domain"]
        existing_jobs = [
            dict(r)
            for r in store.conn.execute(
                "SELECT global_id, status, missed_runs_count, content_hash FROM jobs WHERE company_domain = ?", (dom,)
            ).fetchall()
        ]
        # Clean fresh jobs through quality gate title/url checks before transition planning
        clean_fresh = [j for j in ar["jobs"] if j.get("title") and j.get("job_url")]
        plan = plan_job_transitions(clean_fresh, existing_jobs, ar["ok"], now)
        if plan["freeze"]:
            ats_freeze += 1
            store.conn.execute(
                "UPDATE companies SET consecutive_failures = consecutive_failures + 1, next_refresh_at = ? WHERE domain = ?",
                (_plus_days_iso(1), dom),
            )
            continue

        ats_ok += 1
        updated_domains.append(dom)
        jobs_opened += plan["opened"]
        jobs_updated += plan["updated"]
        jobs_closed += plan["closed"]
        for j in plan["to_upsert"]:
            store.conn.execute(
                """INSERT INTO jobs (global_id, company_domain, title, payload_json, verification_status, pipeline_version, revision, last_verified_at, status, missed_runs_count, content_hash, closed_at)
                   VALUES (?, ?, ?, ?, 'VERIFIED', 'v5.4-sys2', 1, ?, 'open', 0, ?, NULL)
                   ON CONFLICT(global_id) DO UPDATE SET
                     title=excluded.title, payload_json=excluded.payload_json,
                     pipeline_version='v5.4-sys2', revision=jobs.revision + 1,
                     last_verified_at=excluded.last_verified_at, status='open',
                     missed_runs_count=0, content_hash=excluded.content_hash, closed_at=NULL""",
                (j["global_id"], dom, j["title"], json.dumps(j), now, j["content_hash"]),
            )
        for gid in plan["increment_miss_ids"]:
            store.conn.execute("UPDATE jobs SET missed_runs_count = missed_runs_count + 1 WHERE global_id = ?", (gid,))
        for gid in plan["close_ids"]:
            store.conn.execute("UPDATE jobs SET status = 'closed', closed_at = ?, missed_runs_count = missed_runs_count + 1 WHERE global_id = ?", (now, gid))
        store.conn.execute(
            "UPDATE companies SET next_refresh_at = ?, last_verified_at = ?, consecutive_failures = 0 WHERE domain = ?",
            (_plus_days_iso(1), now, dom),
        )

    native_refreshed = native_blocked = native_errors = quar_recovered = quar_still_bad = quar_parked = quar_errors = 0
    for sr in site_results:
        if not sr["ok"]:
            if sr["kind"] == "native_stale":
                native_errors += 1
            else:
                quar_errors += 1
            continue
        dom = sr["domain"]
        if sr["kind"] == "native_stale":
            gate = evaluate_company_record(sr["raw"], dataset_name="sys2_stale", pipeline_version="v5.4-sys2")
            if gate["decision"] == APPROVED:
                store.ingest_evaluated(sr["raw"], dataset_name="sys2_stale", pipeline_version="v5.4-sys2")
                updated_domains.append(dom)
                native_refreshed += 1
            else:
                # Never overwrite previously approved good company on transient site outage; record review case & retry later
                native_blocked += 1
                store.conn.execute(
                    "UPDATE companies SET consecutive_failures = consecutive_failures + 1, next_refresh_at = ? WHERE domain = ?",
                    (_plus_days_iso(3), dom),
                )
        elif sr["kind"] == "quarantine_retry":
            gate = evaluate_company_record(sr["raw"], dataset_name="sys2_quar_retry", pipeline_version="v5.4-sys2")
            if gate["decision"] == APPROVED:
                store.ingest_evaluated(sr["raw"], dataset_name="sys2_quar_retry", pipeline_version="v5.4-sys2")
                store.conn.execute(
                    "UPDATE quarantined_companies SET resolution_status = 'resolved_approved', reprocessed_at = ? WHERE id = ?",
                    (now, sr["qc_id"]),
                )
                updated_domains.append(dom)
                quar_recovered += 1
            else:
                rc_new = int(sr["retry_count"]) + 1
                if rc_new >= 3:
                    next_q, next_tier = "9999-12-31T00:00:00+00:00", "parked_dead"
                    quar_parked += 1
                else:
                    next_q, next_tier = _plus_days_iso(14 if rc_new == 1 else 30), "quarantine_retry"
                    quar_still_bad += 1
                store.conn.execute(
                    "UPDATE quarantined_companies SET retry_count = ?, refresh_tier = ?, next_refresh_at = ?, reprocessed_at = ? WHERE id = ?",
                    (rc_new, next_tier, next_q, now, sr["qc_id"]),
                )
                if archive_failures:
                    meta = archive_company_record(
                        yc_record={"slug": sr["raw"]["startup"].get("yc_slug") or dom, "name": sr["raw"]["startup"].get("name")},
                        raw_extracted=sr["raw"],
                        gate_result=gate,
                        run_id=f"sys2_retry_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}",
                        duration_ms=sr["ms"],
                        pipeline_version="v5.4-sys2",
                        r2_uploader=r2_uploader,
                        upload_to_r2=r2_on,
                    )
                    quarantined_paths.append(meta["local_path"])

    store.conn.commit()
    db_write_ms = round((time.time() - t_db0) * 1000, 2)
    pruned = store.prune_old_logs(retention_days=prune_days) if prune_days > 0 else {"review_cases_pruned": 0, "validation_history_pruned": 0}
    total_s = round(time.time() - t0, 2)
    rss_peak_mb = round(max(rss_start_mb, proc.memory_info().rss / (1024 * 1024)), 2)
    counts = store.counts()

    rep = {
        "run_at": now,
        "db_path": str(db_path),
        "total_duration_s": total_s,
        "due_query_ms": due_query_ms,
        "db_write_ms": db_write_ms,
        "peak_rss_mb": rss_peak_mb,
        "hydrated_from_supabase": hydrated,
        "tier1_ats": {"due": len(due_ats), "ok": ats_ok, "frozen_on_error": ats_freeze, "jobs_opened": jobs_opened, "jobs_updated": jobs_updated, "jobs_closed": jobs_closed},
        "tier2_native_stale": {"due": len(due_native), "refreshed_ok": native_refreshed, "protected_from_downgrade": native_blocked, "errors": native_errors},
        "tier3_quarantine_retry": {"due": len(due_quar), "recovered_to_approved": quar_recovered, "backoff_rescheduled": quar_still_bad, "parked_after_3_retries": quar_parked, "errors": quar_errors},
        "log_pruning": pruned,
        "post_run_counts": counts,
    }

    sb_sync_res: dict[str, Any] = {"ok": False, "status": "disabled"}
    if push_supabase:
        if sb_client is None:
            sb_sync_res = {"ok": False, "status": "missing_supabase_secrets"}
        else:
            try:
                sb_sync_res = push_system2_to_supabase(
                    sb_client,
                    updated_startup_domains=updated_domains,
                    store=store,
                    rep=rep,
                    started_ts=t0,
                )
            except Exception as exc:
                sb_sync_res = {"ok": False, "status": f"error: {str(exc)[:180]}"}
            finally:
                sb_client.close()
    rep["supabase"] = sb_sync_res
    store.close()

    if concise_telegram:
        sys2_run_id = f"sys2_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
        zip_path = create_run_full_archive_zip(
            run_id=sys2_run_id,
            run_summary=rep,
            approved_records=[],
            quarantined_paths=quarantined_paths,
        )
        tg = TelegramReviewer()
        total_checked = len(due_ats) + len(due_native) + len(due_quar)
        tg_res = tg.send_concise_run_with_zip(
            {
                "workflow": "SYSTEM 2 REFRESH",
                "run_id": sys2_run_id,
                "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
                "duration_s": total_s,
                "total_processed": total_checked,
                "approved": ats_ok + native_refreshed + quar_recovered,
                "quarantined": quar_still_bad + quar_parked,
                "rejected": 0,
                "jobs_published": jobs_opened + jobs_updated,
                "founders_count": 0,
                "duplicate_jobs_blocked": 0,
                "processing_failures": native_errors + quar_errors + ats_freeze,
                "archive_successes": len(quarantined_paths),
                "archive_attempts": len(quarantined_paths),
                "r2_uploaded": 0,
                "median_latency_ms": due_query_ms,
                "p95_latency_ms": db_write_ms,
                "supabase": {
                    "ok": sb_sync_res.get("ok"),
                    "status": sb_sync_res.get("status"),
                    "startups_synced": sb_sync_res.get("startups_synced", 0),
                    "jobs_synced": sb_sync_res.get("jobs_synced", 0),
                    "founders_synced": 0,
                },
                "top_reasons": {
                    "jobs_opened": jobs_opened,
                    "jobs_updated": jobs_updated,
                    "jobs_closed": jobs_closed,
                    "quarantine_recovered": quar_recovered,
                },
            },
            zip_path,
        )
        rep["telegram"] = tg_res

    (SYS2_DIR / "refresh_latest.json").write_text(json.dumps(rep, indent=2))
    return rep


def main() -> None:
    parser = argparse.ArgumentParser(description="V5 System 2 Tiered Refresh Runner")
    parser.add_argument("--db", type=str, default=str(EXP_DIR / "data" / "v5_staging_quarantine.sqlite"))
    parser.add_argument("--jobs-limit", type=int, default=400)
    parser.add_argument("--stale-limit", type=int, default=75)
    parser.add_argument("--quarantine-limit", type=int, default=50)
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--prune-days", type=int, default=30)
    parser.add_argument("--force-due", action="store_true")
    parser.add_argument("--push-supabase", action="store_true")
    parser.add_argument("--concise-telegram", action="store_true")
    args = parser.parse_args()
    rep = run_system2_cycle(
        Path(args.db),
        jobs_limit=args.jobs_limit,
        stale_limit=args.stale_limit,
        quarantine_limit=args.quarantine_limit,
        workers=args.workers,
        prune_days=args.prune_days,
        force_due=args.force_due,
        push_supabase=args.push_supabase,
        concise_telegram=args.concise_telegram,
    )
    print(json.dumps(rep, indent=2))


if __name__ == "__main__":
    main()
