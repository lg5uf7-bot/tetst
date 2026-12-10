"""System 2: Refresh Pipeline (ZERO LLM for Jobs; Hash-Gated LLM for Stale Startups/Founders).

Usage:
  python scripts/refresh_due.py --jobs           # Every 12-24h (0 LLM calls)
  python scripts/refresh_due.py --stale          # Every 30-60d (only calls LLM if hash changed)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.agents import LLMExecutionError, run_founders_ceo_agent, run_startup_classifier_agent
from src.ats_engine import fetch_board_jobs_safe, normalize_ats_jobs
from src.config import RunTelemetry, get_settings
from src.tools import FreeToolkit, sha256_text
from src.supabase_client import SupabaseREST, utc_now_iso


async def refresh_due_jobs(db: SupabaseREST) -> tuple[int, int, int, int]:
    """100% deterministic jobs sync via kalil0321/ats-scrapers. ZERO LLM calls."""
    now_iso = utc_now_iso()
    due_boards = db.select_all(
        "startups",
        select="domain,ats_provider,ats_board_slug,ats_next_due_at",
        filters={
            "ats_provider": "not.is.null",
            "ats_next_due_at": f"lte.{now_iso}",
        },
    )
    print(f"[jobs-refresh] {len(due_boards)} verified ATS boards due.")

    boards_polled = 0
    jobs_opened = 0
    jobs_updated = 0
    jobs_closed = 0

    sem = asyncio.Semaphore(10)

    async def poll_one(row: dict[str, Any]) -> tuple[dict[str, Any], list[Any]]:
        async with sem:
            jobs = await fetch_board_jobs_safe(row["ats_provider"], row["ats_board_slug"])
            return row, jobs

    results = await asyncio.gather(*(poll_one(b) for b in due_boards))

    for board, raw_jobs in results:
        domain = board["domain"]
        boards_polled += 1
        fresh_rows = normalize_ats_jobs(
            raw_jobs, domain=domain, ats_type=board["ats_provider"], ats_slug=board["ats_board_slug"]
        )
        fresh_map = {j["global_id"]: j for j in fresh_rows}

        existing = db.select_all(
            "jobs",
            select="global_id,content_hash,status,missed_runs_count,first_seen_at",
            filters={"startup_domain": f"eq.{domain}", "status": "neq.closed"},
        )
        existing_map = {e["global_id"]: e for e in existing}

        to_upsert: list[dict[str, Any]] = []
        for gid, job in fresh_map.items():
            prev = existing_map.get(gid)
            if not prev:
                jobs_opened += 1
                to_upsert.append(job)
            else:
                job["first_seen_at"] = prev["first_seen_at"]
                job["missed_runs_count"] = 0
                job["status"] = "open"
                job["last_verified_at"] = now_iso
                if prev["content_hash"] != job["content_hash"]:
                    jobs_updated += 1
                to_upsert.append(job)

        # Grace-period closure for jobs missing from live ATS feed
        for gid, prev in existing_map.items():
            if gid in fresh_map:
                continue
            misses = int(prev.get("missed_runs_count") or 0) + 1
            if misses >= 2:
                jobs_closed += 1
                db.patch(
                    "jobs",
                    {"global_id": f"eq.{gid}"},
                    {"status": "closed", "missed_runs_count": misses, "closed_at": now_iso, "last_verified_at": now_iso, "updated_at": now_iso},
                )
            else:
                db.patch(
                    "jobs",
                    {"global_id": f"eq.{gid}"},
                    {"status": "suspected_closed", "missed_runs_count": misses, "last_verified_at": now_iso, "updated_at": now_iso},
                )

        if to_upsert:
            db.upsert_batch("jobs", to_upsert, on_conflict="global_id")

        next_due = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
        db.patch(
            "startups",
            {"domain": f"eq.{domain}"},
            {"open_jobs_count": len(fresh_map), "ats_next_due_at": next_due, "last_verified_at": now_iso, "updated_at": now_iso},
        )

    return boards_polled, jobs_opened, jobs_updated, jobs_closed


async def refresh_stale_startups(db: SupabaseREST, toolkit: FreeToolkit, limit: int = 25) -> tuple[int, int]:
    """Hash-gated refresh: only invokes LLM sub-agents if homepage/YC hash changed or CEO missing."""
    now_iso = utc_now_iso()
    due = db.select_all(
        "startups",
        select="domain,name,website_url,yc_slug,yc_batch,one_liner,description,content_hash,github_url",
        filters={"next_due_at": f"lte.{now_iso}"},
    )[:limit]
    print(f"[stale-refresh] {len(due)} startups due for hash check.")

    startups_updated = 0
    founders_updated = 0
    for s in due:
        domain = s["domain"]
        home = await toolkit.fetch_site_local(s["website_url"])
        yc_dp = await toolkit.fetch_yc_data_page(s.get("yc_slug") or "")
        new_hash = sha256_text(
            f"{s.get('one_liner', '')}|{s.get('description', '')}|{home.get('content_hash', '')}|{len(yc_dp.get('founders') or [])}"
        )

        existing_founders = db.select_all(
            "founders", select="name_key,role_type,is_current", filters={"startup_domain": f"eq.{domain}"}
        )
        has_ceo = any(f.get("role_type") in ("current_ceo", "founder_and_ceo") and f.get("is_current") for f in existing_founders)

        next_due = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        if new_hash == s.get("content_hash") and existing_founders and has_ceo:
            # Unchanged: skip LLM completely!
            db.patch("startups", {"domain": f"eq.{domain}"}, {"next_due_at": next_due, "last_verified_at": now_iso, "updated_at": now_iso})
            continue

        # Changed or missing CEO -> run only the needed sub-agent(s)
        try:
            if new_hash != s.get("content_hash"):
                gh_cand = (s.get("github_url") or "").rstrip("/").split("/")[-1]
                gh_data = await toolkit.fetch_github_org(gh_cand, domain) if gh_cand else {}
                cls, _ = await run_startup_classifier_agent(toolkit, s, home, gh_data)
                db.patch(
                    "startups",
                    {"domain": f"eq.{domain}"},
                    {
                        "primary_category": cls.primary_category,
                        "sub_categories": cls.sub_categories,
                        "smart_tags": cls.smart_tags,
                        "use_cases": cls.use_cases,
                        "ai_tier": cls.ai_tier,
                        "what_sets_it_apart": cls.what_sets_it_apart,
                        "content_hash": new_hash,
                        "last_verified_at": now_iso,
                        "last_enriched_at": now_iso,
                        "next_due_at": next_due,
                        "updated_at": now_iso,
                    },
                )
                startups_updated += 1

            if not existing_founders or not has_ceo or new_hash != s.get("content_hash"):
                seed_people = list(yc_dp.get("founders") or [])
                f_out = await run_founders_ceo_agent(toolkit, domain, s["name"], seed_people)
                f_rows = [
                    {
                        "startup_domain": domain,
                        "name_key": f.full_name.strip().lower(),
                        "full_name": f.full_name.strip(),
                        "role_type": f.role_type,
                        "title": f.title,
                        "is_current": f.is_current,
                        "headline": f.headline[:240],
                        "location": f.location[:120],
                        "bio": f.bio[:1000],
                        "avatar_url": f.avatar_url,
                        "social_links": f.social_links,
                        "past_companies": f.past_companies,
                        "education": f.education,
                        "is_repeat_founder": f.is_repeat_founder,
                        "sources_used": f.sources_used,
                        "evidence_url": f.evidence_url,
                        "confidence": f.confidence,
                        "last_verified_at": now_iso,
                        "updated_at": now_iso,
                    }
                    for f in f_out.founders
                ]
                if f_rows:
                    db.upsert_batch("founders", f_rows, on_conflict="startup_domain,name_key")
                    founders_updated += len(f_rows)
        except LLMExecutionError as exc:
            print(f"  [!] Stale LLM refresh failed for {domain}: {exc}")

    return startups_updated, founders_updated


async def run_refresh(do_jobs: bool, do_stale: bool, stale_limit: int) -> None:
    t0 = time.time()
    cfg = get_settings()
    if not cfg.supabase_url or not cfg.supabase_service_role_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required for refresh_due.py")

    db = SupabaseREST(cfg.supabase_url, cfg.supabase_service_role_key)
    telemetry = RunTelemetry()
    toolkit = FreeToolkit(cfg, telemetry=telemetry)
    db_run_id = db.start_run("refresh_due")
    try:
        boards = opened = updated = closed = s_upd = f_upd = 0
        if do_jobs:
            boards, opened, updated, closed = await refresh_due_jobs(db)
        if do_stale:
            s_upd, f_upd = await refresh_stale_startups(db, toolkit, limit=stale_limit)

        run_status = "partial_failure" if (telemetry.llm_failed > 0 or telemetry.tool_errors) else "success"
        report_dict = telemetry.to_report_dict()
        db.finish_run(
            db_run_id,
            t0,
            run_status,
            startups_synced=s_upd,
            founders_synced=f_upd,
            boards_polled=boards,
            jobs_opened=opened,
            jobs_updated=updated,
            jobs_closed=closed,
            notes=telemetry.summary(),
            run_report=report_dict,
        )
        print(
            f"[refresh] Done in {time.time() - t0:.1f}s -> boards={boards}, opened={opened}, updated={updated}, closed={closed}, stale_startups={s_upd}, founders={f_upd}"
        )
    except Exception as exc:
        db.finish_run(db_run_id, t0, "failed", notes=str(exc)[:500], run_report=telemetry.to_report_dict())
        raise
    finally:
        await toolkit.aclose()
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="System 2: Deterministic Jobs + Hash-Gated Stale Refresh")
    parser.add_argument("--jobs", action="store_true", help="Refresh due ATS job boards (0 LLM calls)")
    parser.add_argument("--stale", action="store_true", help="Refresh stale startups/founders (hash-gated LLM)")
    parser.add_argument("--stale-limit", type=int, default=25)
    args = parser.parse_args()
    if not args.jobs and not args.stale:
        args.jobs = True
    asyncio.run(run_refresh(args.jobs, args.stale, args.stale_limit))


if __name__ == "__main__":
    main()
