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
from src.ats_engine import (
    detect_ats_deterministic,
    fetch_board_jobs_result,
    normalize_ats_jobs,
)
from src.config import RunTelemetry, build_litellm_router, get_settings
from src.guardrails import compute_content_hash
from src.notifications import dispatch_run_notifications
from src.supabase_client import SupabaseREST, utc_now_iso
from src.tools import FreeToolkit, clean_plain_text


def plan_job_transitions(
    fresh_rows: list[dict[str, Any]],
    existing_rows: list[dict[str, Any]],
    fetch_ok: bool,
    now_iso: str,
) -> dict[str, Any]:
    if not fetch_ok:
        return {
            "freeze": True,
            "to_upsert": [],
            "suspect_by_misses": {},
            "close_by_misses": {},
            "opened": 0,
            "updated": 0,
            "closed": 0,
            "open_count": None,
        }

    fresh_map = {j["global_id"]: j for j in fresh_rows}
    existing_map = {e["global_id"]: e for e in existing_rows}

    to_upsert: list[dict[str, Any]] = []
    opened = 0
    updated = 0

    for gid, job in fresh_map.items():
        prev = existing_map.get(gid)
        if not prev:
            opened += 1
            to_upsert.append(job)
        else:
            changed = prev.get("content_hash") != job["content_hash"]
            reopened = prev.get("status") != "open" or int(prev.get("missed_runs_count") or 0) > 0
            if changed:
                updated += 1
            if changed or reopened:
                row = dict(job)
                row["first_seen_at"] = prev.get("first_seen_at") or now_iso
                row["missed_runs_count"] = 0
                row["status"] = "open"
                row["closed_at"] = None
                row["last_verified_at"] = now_iso
                row["last_seen_at"] = now_iso
                to_upsert.append(row)

    active_prev_count = sum(1 for e in existing_rows if e.get("status") != "closed")
    mass_drop = active_prev_count >= 4 and len(fresh_map) == 0
    close_threshold = 4 if mass_drop else 3

    suspect_by_misses: dict[int, list[str]] = {}
    close_by_misses: dict[int, list[str]] = {}
    closed = 0

    for gid, prev in existing_map.items():
        if gid in fresh_map or prev.get("status") == "closed":
            continue
        misses = int(prev.get("missed_runs_count") or 0) + 1
        if misses >= close_threshold:
            closed += 1
            close_by_misses.setdefault(misses, []).append(gid)
        else:
            suspect_by_misses.setdefault(misses, []).append(gid)

    return {
        "freeze": False,
        "to_upsert": to_upsert,
        "suspect_by_misses": suspect_by_misses,
        "close_by_misses": close_by_misses,
        "opened": opened,
        "updated": updated,
        "closed": closed,
        "open_count": len(fresh_map),
    }


async def refresh_due_jobs(
    db: SupabaseREST, jobs_limit: int = 400, telemetry: RunTelemetry | None = None
) -> tuple[int, int, int, int]:
    now_iso = utc_now_iso()
    due_boards = db.select_all(
        "startups",
        select="domain,ats_provider,ats_board_slug,ats_next_due_at,open_jobs_count",
        filters={
            "ats_provider": "not.is.null",
            "ats_next_due_at": f"lte.{now_iso}",
        },
        order="ats_next_due_at.asc",
        max_rows=jobs_limit,
    )
    print(f"[jobs-refresh] {len(due_boards)} verified ATS boards due (limit={jobs_limit}).")

    boards_polled = 0
    jobs_opened = 0
    jobs_updated = 0
    jobs_closed = 0

    sem = asyncio.Semaphore(10)

    async def poll_one(row: dict[str, Any]) -> tuple[dict[str, Any], Any]:
        async with sem:
            res = await fetch_board_jobs_result(row["ats_provider"], row["ats_board_slug"])
            return row, res

    results = await asyncio.gather(*(poll_one(b) for b in due_boards))

    for board, res in results:
        domain = board["domain"]
        boards_polled += 1
        if telemetry is not None:
            telemetry.record_tool_call(
                f"ats:{board['ats_provider']}",
                ok=bool(res.ok),
                msg="" if res.ok else f"{domain}: {getattr(res, 'error', 'fetch_failed') or 'fetch_failed'}",
            )
        if not res.ok:
            backoff_due = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            db.patch(
                "startups",
                {"domain": f"eq.{domain}"},
                {"ats_next_due_at": backoff_due, "updated_at": now_iso},
            )
            continue

        fresh_rows = normalize_ats_jobs(
            res.jobs, domain=domain, ats_type=board["ats_provider"], ats_slug=board["ats_board_slug"]
        )
        existing = db.select_all(
            "jobs",
            select="global_id,content_hash,status,missed_runs_count,first_seen_at",
            filters={"startup_domain": f"eq.{domain}"},
        )
        plan = plan_job_transitions(fresh_rows, existing, fetch_ok=True, now_iso=now_iso)

        jobs_opened += plan["opened"]
        jobs_updated += plan["updated"]
        jobs_closed += plan["closed"]

        if plan["to_upsert"]:
            db.upsert_batch("jobs", plan["to_upsert"], on_conflict="global_id")

        for misses, gids in plan["suspect_by_misses"].items():
            db.patch_in(
                "jobs",
                "global_id",
                gids,
                {"status": "suspected_closed", "missed_runs_count": misses, "last_verified_at": now_iso, "updated_at": now_iso},
            )

        for misses, gids in plan["close_by_misses"].items():
            db.patch_in(
                "jobs",
                "global_id",
                gids,
                {"status": "closed", "missed_runs_count": misses, "closed_at": now_iso, "last_verified_at": now_iso, "updated_at": now_iso},
            )

        open_count = int(plan["open_count"] or 0)
        next_hours = 12 if open_count > 0 else 168
        next_due = (datetime.now(timezone.utc) + timedelta(hours=next_hours)).isoformat()
        db.patch(
            "startups",
            {"domain": f"eq.{domain}"},
            {"open_jobs_count": open_count, "ats_next_due_at": next_due, "last_verified_at": now_iso, "updated_at": now_iso},
        )

    return boards_polled, jobs_opened, jobs_updated, jobs_closed


async def refresh_stale_startups(db: SupabaseREST, toolkit: FreeToolkit, limit: int = 25) -> tuple[int, int]:
    now_iso = utc_now_iso()
    due = db.select_all(
        "startups",
        select="domain,name,website_url,yc_slug,yc_batch,one_liner,description,content_hash,github_url,ats_provider,hq_location,funding_stage,social_links,contact_emails",
        filters={"next_due_at": f"lte.{now_iso}"},
        order="next_due_at.asc",
        max_rows=limit,
    )
    print(f"[stale-refresh] {len(due)} startups due for hash check.")

    startups_updated = 0
    founders_updated = 0
    for s in due:
        s_t0 = time.time()
        domain = s["domain"]
        home = await toolkit.fetch_site_local(s["website_url"])
        yc_dp = await toolkit.fetch_yc_data_page(s.get("yc_slug") or "")
        new_hash = compute_content_hash(
            one_liner=s.get("one_liner") or "",
            description=s.get("description") or "",
            main_text=home.get("markdown", ""),
            yc_founders=yc_dp.get("founders") or [],
        )

        existing_founders = db.select_all(
            "founders", select="name_key,role_type,is_current", filters={"startup_domain": f"eq.{domain}"}
        )
        has_ceo = any(f.get("role_type") in ("current_ceo", "founder_and_ceo") and f.get("is_current") for f in existing_founders)

        next_due = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()
        ats_rechecked = False

        if not s.get("ats_provider"):
            careers_links = list(home.get("careers_links") or [])
            det_ats = await detect_ats_deterministic(
                toolkit=toolkit,
                domain=domain,
                company_name=s["name"],
                careers_urls=careers_links,
                homepage_html=home.get("raw_html_head", ""),
                skip_path_probes=not home.get("ok"),
            )
            if det_ats.get("status") == "verified" and det_ats.get("ats_provider"):
                norm_jobs = normalize_ats_jobs(
                    det_ats.get("jobs") or [],
                    domain=domain,
                    ats_type=det_ats["ats_provider"],
                    ats_slug=det_ats["ats_board_slug"],
                )
                if norm_jobs:
                    db.upsert_batch("jobs", norm_jobs, on_conflict="global_id")
                ats_due = (datetime.now(timezone.utc) + timedelta(hours=12 if norm_jobs else 168)).isoformat()
                db.patch(
                    "startups",
                    {"domain": f"eq.{domain}"},
                    {
                        "ats_provider": det_ats["ats_provider"],
                        "ats_board_slug": det_ats["ats_board_slug"],
                        "ats_confidence": det_ats.get("confidence_score", 95),
                        "careers_type": "ats",
                        "careers_url": det_ats.get("careers_url") or None,
                        "open_jobs_count": len(norm_jobs),
                        "ats_next_due_at": ats_due,
                        "updated_at": now_iso,
                    },
                )
                ats_rechecked = True

        if new_hash == s.get("content_hash") and existing_founders and has_ceo:
            db.patch("startups", {"domain": f"eq.{domain}"}, {"next_due_at": next_due, "last_verified_at": now_iso, "updated_at": now_iso})
            continue

        try:
            startup_patch: dict[str, Any] = {
                "next_due_at": next_due,
                "last_verified_at": now_iso,
                "updated_at": now_iso,
            }
            if new_hash != s.get("content_hash") or ats_rechecked:
                gh_cand = (s.get("github_url") or "").rstrip("/").split("/")[-1] or (home.get("github_org") or "")
                gh_data = await toolkit.fetch_github_org(gh_cand, domain) if gh_cand else {}
                seed_obj = {
                    "domain": domain,
                    "name": s["name"],
                    "yc_batch": s.get("yc_batch") or "",
                    "one_liner": s.get("one_liner") or "",
                    "description": s.get("description") or "",
                    "hq_location": s.get("hq_location") or "",
                    "stage": s.get("funding_stage") or "",
                    "tags": [],
                    "company_socials": s.get("social_links") or {},
                    "site_emails": home.get("emails") or [],
                }
                cls, _ = await run_startup_classifier_agent(toolkit, seed_obj, home, gh_data)
                startup_patch.update(
                    {
                        "primary_category": cls.primary_category,
                        "sub_categories": cls.sub_categories,
                        "smart_tags": cls.smart_tags,
                        "use_cases": cls.use_cases,
                        "ai_tier": cls.ai_tier,
                        "business_model": cls.business_model or None,
                        "pricing_model": cls.pricing_model,
                        "target_customer": cls.target_customer or None,
                        "what_sets_it_apart": clean_plain_text(cls.what_sets_it_apart) or None,
                        "hq_location": cls.hq_location or s.get("hq_location") or None,
                        "country": cls.country or None,
                        "funding_stage": cls.funding_stage or s.get("funding_stage") or None,
                        "total_raised_usd": cls.total_raised_usd,
                        "is_open_source": bool(cls.is_open_source),
                        "github_url": gh_data.get("github_url") or (cls.social_links or {}).get("github") or s.get("github_url") or None,
                        "github_stars": gh_data.get("github_stars", 0),
                        "social_links": cls.social_links,
                        "contact_emails": cls.contact_emails,
                        "content_hash": new_hash,
                        "last_enriched_at": now_iso,
                    }
                )
                startups_updated += 1

            if not existing_founders or not has_ceo or new_hash != s.get("content_hash"):
                about_data, team_data, wiki_people = await asyncio.gather(
                    toolkit.fetch_site_local(f"https://{domain}/about") if home.get("ok") else asyncio.sleep(0, result={}),
                    toolkit.fetch_site_local(f"https://{domain}/team") if home.get("ok") else asyncio.sleep(0, result={}),
                    toolkit.fetch_wikipedia_founders(s["name"], domain),
                )
                seed_people = list(yc_dp.get("founders") or [])
                for pg in (home, about_data, team_data):
                    if isinstance(pg, dict) and pg.get("ok"):
                        seed_people.extend(pg.get("jsonld_people") or [])
                        seed_people.extend(pg.get("dom_people") or [])
                seed_people.extend(wiki_people or [])

                f_out = await run_founders_ceo_agent(toolkit, domain, s["name"], seed_people)
                f_rows = []
                fresh_keys: set[str] = set()
                for f in f_out.founders:
                    nk = f.full_name.strip().lower()
                    if not nk or nk in fresh_keys:
                        continue
                    fresh_keys.add(nk)
                    f_rows.append(
                        {
                            "startup_domain": domain,
                            "name_key": nk,
                            "full_name": f.full_name.strip(),
                            "role_type": f.role_type,
                            "title": f.title,
                            "is_current": f.is_current,
                            "headline": f.headline[:240],
                            "location": f.location[:120],
                            "bio": f.bio[:1000],
                            "avatar_url": f.avatar_url or None,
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
                    )
                if f_rows:
                    db.upsert_batch("founders", f_rows, on_conflict="startup_domain,name_key")
                    founders_updated += len(f_rows)
                    departed = [
                        ef["name_key"]
                        for ef in existing_founders
                        if ef.get("is_current") and ef["name_key"] not in fresh_keys
                    ]
                    if departed:
                        db.patch_in(
                            "founders",
                            "name_key",
                            departed,
                            {"is_current": False, "last_verified_at": now_iso, "updated_at": now_iso},
                            extra_filters={"startup_domain": f"eq.{domain}"},
                        )

            db.patch("startups", {"domain": f"eq.{domain}"}, startup_patch)
            toolkit.telemetry.add_startup_trace(
                {
                    "domain": domain,
                    "yc_batch": s.get("yc_batch") or "—",
                    "status": "ok",
                    "duration_s": round(time.time() - s_t0, 2),
                    "category": startup_patch.get("primary_category") or "stale_refresh",
                    "careers_type": "ats" if s.get("ats_provider") else "stale_check",
                    "ats_provider": s.get("ats_provider") or "",
                    "jobs": 0,
                    "founders": founders_updated,
                    "emails": len(startup_patch.get("contact_emails") or []),
                    "llm_sources": [],
                }
            )
        except LLMExecutionError as exc:
            print(f"  [!] Stale LLM refresh failed for {domain}: {exc}")
            toolkit.telemetry.add_startup_trace(
                {
                    "domain": domain,
                    "yc_batch": s.get("yc_batch") or "—",
                    "status": "failed",
                    "duration_s": round(time.time() - s_t0, 2),
                    "error": str(exc)[:200],
                }
            )

    return startups_updated, founders_updated


async def run_refresh(do_jobs: bool, do_stale: bool, stale_limit: int, jobs_limit: int) -> None:
    t0 = time.time()
    started_at_iso = utc_now_iso()
    cfg = get_settings()
    if not cfg.supabase_url or not cfg.supabase_service_role_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required for refresh_due.py")

    db = SupabaseREST(cfg.supabase_url, cfg.supabase_service_role_key)
    telemetry = RunTelemetry()
    if do_stale:
        _, chain_labels = build_litellm_router(cfg)
        telemetry.router_models_configured = chain_labels
    toolkit = FreeToolkit(cfg, telemetry=telemetry)
    db_run_id = db.start_run("refresh_due")
    boards = opened = updated = closed = s_upd = f_upd = 0
    try:
        if do_jobs:
            boards, opened, updated, closed = await refresh_due_jobs(db, jobs_limit=jobs_limit, telemetry=telemetry)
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
        await dispatch_run_notifications(
            cfg=cfg,
            workflow_name="refresh_due",
            status=run_status,
            started_ts=t0,
            started_at_iso=started_at_iso,
            telemetry=telemetry,
            metrics={
                "boards_polled": boards,
                "jobs_opened": opened,
                "jobs_updated": updated,
                "jobs_closed": closed,
                "startups_synced": s_upd,
                "founders_synced": f_upd,
            },
        )
    except Exception as exc:
        db.finish_run(db_run_id, t0, "failed", notes=str(exc)[:500], run_report=telemetry.to_report_dict())
        await dispatch_run_notifications(
            cfg=cfg,
            workflow_name="refresh_due",
            status="failed",
            started_ts=t0,
            started_at_iso=started_at_iso,
            telemetry=telemetry,
            metrics={
                "boards_polled": boards,
                "jobs_opened": opened,
                "jobs_updated": updated,
                "jobs_closed": closed,
                "startups_synced": s_upd,
                "founders_synced": f_upd,
            },
            fatal_error=f"{type(exc).__name__}: {str(exc)[:240]}",
        )
        raise
    finally:
        await toolkit.aclose()
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="System 2: Deterministic Jobs + Hash-Gated Stale Refresh")
    parser.add_argument("--jobs", action="store_true", help="Refresh due ATS job boards (0 LLM calls)")
    parser.add_argument("--stale", action="store_true", help="Refresh stale startups/founders (hash-gated LLM)")
    parser.add_argument("--stale-limit", type=int, default=25)
    parser.add_argument("--jobs-limit", type=int, default=400)
    args = parser.parse_args()
    if not args.jobs and not args.stale:
        args.jobs = True
    asyncio.run(run_refresh(args.jobs, args.stale, args.stale_limit, args.jobs_limit))


if __name__ == "__main__":
    main()
