"""System 1: Daily Discovery & LiteLLM Specialist Sub-Agent Enrichment Pipeline (v4).

Usage:
  python scripts/discover_daily.py --limit 20 --hiring-only
  python scripts/discover_daily.py --slugs posthog,supabase,resend,vanta,stripe
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.agents import (
    LLMExecutionError,
    run_ats_careers_agent,
    run_founders_ceo_agent,
    run_startup_classifier_agent,
)
from src.ats_engine import detect_ats_deterministic, normalize_ats_jobs
from src.config import RunTelemetry, build_litellm_router, get_settings
from src.guardrails import compute_content_hash
from src.notifications import dispatch_run_notifications
from src.tools import BAD_EMAIL_PREFIXES, FreeToolkit, clean_domain, clean_plain_text
from src.supabase_client import SupabaseREST


def _batch_sort_key(row: dict[str, Any]) -> tuple[int, int]:
    is_hiring = 1 if row.get("isHiring") else 0
    batch = str(row.get("batch") or "")
    m = re.search(r"(\d{4})", batch)
    yr = int(m.group(1)) if m else 0
    if yr == 0:
        m2 = re.search(r"[WSF](\d{2})\b", batch)
        if m2:
            yr = 2000 + int(m2.group(1))
    return (is_hiring, yr)


async def process_single_startup(
    sem: asyncio.Semaphore,
    toolkit: FreeToolkit,
    yc_row: dict[str, Any],
) -> dict[str, Any]:
    async with sem:
        s_t0 = time.time()
        name = (yc_row.get("name") or "").strip()
        website = (yc_row.get("website") or "").strip()
        domain = clean_domain(website)
        yc_slug = (yc_row.get("slug") or "").strip()
        if not website.startswith("http"):
            website = f"https://{domain}"

        yc_dp_task = toolkit.fetch_yc_data_page(yc_slug)
        home_task = toolkit.fetch_site_local(website)
        wiki_task = toolkit.fetch_wikipedia_founders(name, domain)
        yc_dp, home_data, wiki_people = await asyncio.gather(yc_dp_task, home_task, wiki_task)

        liveness = home_data.get("liveness") or ("alive" if home_data.get("ok") else "unreachable")
        # If homepage redirected to an unrelated domain (e.g. Acquired atomicalchemy.us -> oklo.com),
        # ignore target domain's footer socials/emails/careers so acquirer metadata never leaks onto startup.
        if liveness == "redirected":
            fdom = home_data.get("final_domain") or ""
            name_root = re.sub(r"[^a-z0-9]", "", name.lower())
            fdom_root = re.sub(r"[^a-z0-9]", "", fdom.split(".")[0].lower())
            if name_root and name_root not in fdom_root and fdom_root not in name_root:
                home_data = {**home_data, "ok": False, "social_map": {}, "emails": [], "careers_links": [], "contact_links": [], "github_org": ""}

        about_data: dict[str, Any] = {}
        team_data: dict[str, Any] = {}
        extra_pages: list[dict[str, Any]] = []
        if liveness == "alive":
            about_data, team_data = await asyncio.gather(
                toolkit.fetch_site_local(f"https://{domain}/about"),
                toolkit.fetch_site_local(f"https://{domain}/team"),
            )
            seen_fetched = {
                (home_data.get("url") or "").rstrip("/"),
                f"https://{domain}/about",
                f"https://{domain}/team",
            }
            extra_urls = [u for u in (home_data.get("contact_links") or []) if u.rstrip("/") not in seen_fetched][:3]
            if extra_urls:
                extra_pages = list(await asyncio.gather(*(toolkit.fetch_site_local(u) for u in extra_urls)))

        # ONLY fetch GitHub org when an explicit GitHub link exists on YC or the startup's own website (NO blind guessing!)
        gh_cand = ""
        if yc_dp.get("github_url"):
            gh_cand = yc_dp["github_url"].rstrip("/").split("/")[-1]
        elif home_data.get("github_org"):
            gh_cand = home_data["github_org"]
        elif about_data.get("github_org"):
            gh_cand = about_data["github_org"]
        gh_data = await toolkit.fetch_github_org(gh_cand, domain) if gh_cand else {}

        site_emails: list[str] = []
        for pg in (home_data, about_data, team_data, *extra_pages):
            if pg.get("ok"):
                for em in pg.get("emails") or []:
                    if em not in site_emails:
                        site_emails.append(em)

        seed = {
            "domain": domain,
            "name": name,
            "yc_slug": yc_slug,
            "yc_batch": yc_dp.get("batch_name") or yc_row.get("batch") or "",
            "one_liner": clean_plain_text(yc_row.get("one_liner") or ""),
            "description": clean_plain_text(yc_dp.get("long_description") or yc_row.get("long_description") or ""),
            "tags": yc_dp.get("tags") or yc_row.get("tags") or [],
            "company_socials": yc_dp.get("company_socials") or {},
            "hq_location": yc_row.get("all_locations") or "",
            "stage": yc_row.get("stage") or "",
            "team_size": yc_dp.get("team_size") or yc_row.get("team_size"),
            "year_founded": yc_dp.get("year_founded"),
            "site_emails": site_emails,
        }

        seed_people: list[dict[str, Any]] = []
        seed_people.extend(yc_dp.get("founders") or [])
        for page in (home_data, about_data, team_data, *extra_pages):
            if page.get("ok"):
                seed_people.extend(page.get("jsonld_people") or [])
                seed_people.extend(page.get("dom_people") or [])
        seed_people.extend(wiki_people or [])

        careers_links = list(home_data.get("careers_links") or [])
        for pg in (about_data, *extra_pages):
            if pg.get("ok"):
                careers_links.extend(pg.get("careers_links") or [])
        if liveness in ("alive", "bot_blocked"):
            ats_res = await detect_ats_deterministic(
                toolkit=toolkit,
                domain=domain,
                company_name=name,
                careers_urls=list(dict.fromkeys(careers_links)),
                homepage_html=home_data.get("raw_html_head", ""),
            )
        else:
            # Skip hammering unreachable/parked/redirected company paths; still probe Tier 2 ATS boards safely
            ats_res = await detect_ats_deterministic(
                toolkit=toolkit,
                domain=domain,
                company_name=name,
                careers_urls=[],
                homepage_html="",
                skip_path_probes=True,
            )
        for em in ats_res.get("emails") or []:
            if em not in site_emails:
                site_emails.append(em)

        try:
            cls_task = run_startup_classifier_agent(toolkit, seed, home_data, gh_data)
            fnd_task = run_founders_ceo_agent(toolkit, domain, name, seed_people)
            if ats_res.get("status") != "verified" and ats_res.get("has_careers_signal"):
                ats_task = run_ats_careers_agent(toolkit, domain, name, ats_res)
                (classified, cls_sources), founders_out, ats_res = await asyncio.gather(cls_task, fnd_task, ats_task)
            else:
                (classified, cls_sources), founders_out = await asyncio.gather(cls_task, fnd_task)
        except LLMExecutionError as exc:
            print(f"  [!] SKIPPED {domain} (LLM failed, NO fallback garbage saved): {exc}")
            toolkit.telemetry.add_startup_trace(
                {
                    "domain": domain,
                    "status": "failed",
                    "duration_s": round(time.time() - s_t0, 2),
                    "error": str(exc)[:200],
                }
            )
            return {"failed_domain": domain, "error": str(exc)}

        raw_jobs = ats_res.get("jobs") or []
        norm_jobs: list[dict[str, Any]] = []
        if ats_res.get("status") == "verified" and raw_jobs:
            norm_jobs = normalize_ats_jobs(
                raw_jobs,
                domain=domain,
                ats_type=ats_res["ats_provider"],
                ats_slug=ats_res["ats_board_slug"],
            )

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()
        chash = compute_content_hash(
            one_liner=seed["one_liner"],
            description=seed["description"],
            main_text=home_data.get("markdown", ""),
            yc_founders=yc_dp.get("founders") or [],
        )

        startup_sources = ["yc_oss"]
        if yc_dp:
            startup_sources.append("yc_data_page")
        if home_data.get("ok"):
            startup_sources.append("website_html")
        if gh_data:
            startup_sources.append("github_api")
        if ats_res.get("ats_provider"):
            startup_sources.append(f"ats_scrapers:{ats_res['ats_provider']}")
        startup_sources.extend(cls_sources)
        startup_sources = list(dict.fromkeys(startup_sources))

        def _ne(val: str | None) -> str | None:
            v = (val or "").strip()
            return v if v else None

        full_description = clean_plain_text(seed["description"] or classified.description_enriched or seed["one_liner"])
        is_oss = bool(classified.is_open_source)
        gh_url = _ne(gh_data.get("github_url") or (classified.social_links or {}).get("github", ""))
        merged_emails = [
            em.lower()
            for em in dict.fromkeys((classified.contact_emails or []) + site_emails)
            if "@" in em
            and not em.lower().startswith(BAD_EMAIL_PREFIXES)
            and (
                em.split("@")[-1].lower() == "gmail.com"
                or em.split("@")[-1].lower() == domain
                or em.split("@")[-1].lower().endswith(f".{domain}")
            )
        ][:8]

        startup_row = {
            "domain": domain,
            "name": name,
            "website_url": website,
            "yc_slug": _ne(yc_slug),
            "yc_batch": _ne(seed["yc_batch"]),
            "one_liner": _ne(seed["one_liner"]),
            "description": _ne(full_description[:4000]),
            "primary_category": classified.primary_category,
            "sub_categories": classified.sub_categories,
            "smart_tags": classified.smart_tags,
            "use_cases": classified.use_cases,
            "ai_tier": classified.ai_tier,
            "business_model": _ne(classified.business_model),
            "pricing_model": _ne(classified.pricing_model),
            "target_customer": _ne(classified.target_customer),
            "what_sets_it_apart": _ne(classified.what_sets_it_apart),
            "hq_location": _ne(classified.hq_location or seed["hq_location"]),
            "country": _ne(classified.country),
            "funding_stage": _ne(classified.funding_stage or seed["stage"]),
            "total_raised_usd": classified.total_raised_usd,
            "year_founded": seed["year_founded"],
            "team_size": seed["team_size"],
            "is_open_source": is_oss,
            "github_url": gh_url,
            "github_stars": gh_data.get("github_stars", 0),
            "social_links": classified.social_links,
            "contact_emails": merged_emails,
            "ats_provider": _ne(ats_res.get("ats_provider")),
            "ats_board_slug": _ne(ats_res.get("ats_board_slug")),
            "ats_confidence": ats_res.get("confidence_score", 0),
            "careers_type": ats_res.get("careers_type", "unknown"),
            "careers_url": _ne(ats_res.get("careers_url")),
            "custom_careers_evidence": _ne(ats_res.get("custom_careers_evidence")),
            "liveness_status": liveness,
            "open_jobs_count": len(norm_jobs),
            "data_sources": startup_sources,
            "content_hash": chash,
            "last_verified_at": now_iso,
            "last_enriched_at": now_iso,
            "next_due_at": (now_dt + timedelta(days=30)).isoformat(),
            "ats_next_due_at": (now_dt + timedelta(hours=12 if norm_jobs else 168)).isoformat(),
            "updated_at": now_iso,
        }

        founder_rows = []
        seen_names: set[str] = set()
        for f in founders_out.founders:
            nk = f.full_name.strip().lower()
            if not nk or nk in seen_names:
                continue
            seen_names.add(nk)
            founder_rows.append(
                {
                    "startup_domain": domain,
                    "name_key": nk,
                    "full_name": f.full_name.strip(),
                    "role_type": f.role_type,
                    "title": _ne(f.title),
                    "is_current": f.is_current,
                    "headline": _ne(f.headline[:240]),
                    "location": _ne(f.location[:120]),
                    "bio": _ne(f.bio[:1000]),
                    "avatar_url": _ne(f.avatar_url),
                    "social_links": f.social_links,
                    "past_companies": f.past_companies,
                    "education": f.education,
                    "is_repeat_founder": f.is_repeat_founder,
                    "sources_used": f.sources_used,
                    "evidence_url": _ne(f.evidence_url),
                    "confidence": f.confidence,
                    "last_verified_at": now_iso,
                    "updated_at": now_iso,
                }
            )

        review_rows = []
        if ats_res.get("status") != "verified" and ats_res.get("review_candidate"):
            review_rows.append(ats_res["review_candidate"])

        snapshot_row = {
            "entity_type": "startup",
            "entity_id": domain,
            "source_name": "yc_discovery_bundle",
            "source_url": yc_dp.get("yc_url") or website,
            "content_hash": chash,
            "retrieved_at": now_iso,
            "raw_json": {
                "yc_founders_count": len(yc_dp.get("founders") or []),
                "ats_evidence": ats_res.get("evidence", ""),
                "home_ok": bool(home_data.get("ok")),
                "data_sources": startup_sources,
            },
        }

        print(
            f"  [+] {domain:<24} | {seed['yc_batch']:<11} | cat={startup_row['primary_category']:<18} "
            f"| oss={str(is_oss):<5} ({startup_row['github_stars']}★) "
            f"| ats={str(startup_row['ats_provider'] or startup_row['careers_type']):<14} ({startup_row['ats_confidence']}) "
            f"| jobs={len(norm_jobs):<4} | founders={len(founder_rows)}"
        )
        toolkit.telemetry.add_startup_trace(
            {
                "domain": domain,
                "yc_batch": seed["yc_batch"],
                "status": "ok",
                "duration_s": round(time.time() - s_t0, 2),
                "category": startup_row["primary_category"],
                "careers_type": startup_row["careers_type"],
                "ats_provider": startup_row["ats_provider"] or "",
                "jobs": len(norm_jobs),
                "founders": len(founder_rows),
                "emails": len(merged_emails),
                "llm_sources": [s for s in cls_sources if s.startswith("llm:")],
            }
        )
        return {
            "startup": startup_row,
            "founders": founder_rows,
            "jobs": norm_jobs,
            "reviews": review_rows,
            "snapshot": snapshot_row,
        }


async def run_discovery(
    limit: int,
    slugs: list[str] | None,
    sort_by: str,
    hiring_only: bool,
) -> None:
    t0 = time.time()
    started_at_iso = datetime.now(timezone.utc).isoformat()
    cfg = get_settings()
    telemetry = RunTelemetry()
    router, chain_labels = build_litellm_router(cfg)
    telemetry.router_models_configured = chain_labels
    if router is None:
        raise RuntimeError("GEMINI_API_KEY or OPENROUTER_API_KEY is required.")
    print(f"[llm] Direct LiteLLM Router ({len(chain_labels)} models): {' -> '.join(chain_labels)}")

    if not cfg.supabase_url or not cfg.supabase_service_role_key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required.")

    toolkit = FreeToolkit(cfg, telemetry=telemetry)
    db = SupabaseREST(cfg.supabase_url, cfg.supabase_service_role_key)
    db_run_id = db.start_run("discover_daily")

    selected_count = 0
    total_startups = 0
    total_founders = 0
    total_jobs = 0
    total_reviews = 0
    total_boards = 0
    failed_domains: list[str] = []

    try:
        print("[1/3] Fetching YC seed catalog (yc-oss)...")
        all_yc = await toolkit.fetch_yc_oss_all()

        existing_domains: set[str] = set()
        if not slugs:
            rows = db.select_all("startups", select="domain")
            existing_domains = {r["domain"] for r in rows}
            print(f"      Found {len(existing_domains)} existing startups in Supabase (skipping duplicates).")

        selected: list[dict[str, Any]] = []
        if slugs:
            slug_map = {str(r.get("slug", "")).lower(): r for r in all_yc if r.get("slug")}
            for s in slugs:
                r = slug_map.get(s.lower().strip())
                if r and clean_domain(r.get("website")):
                    selected.append(r)
        else:
            pool = [
                r for r in all_yc
                if clean_domain(r.get("website"))
                and clean_domain(r.get("website")) not in existing_domains
                and (not hiring_only or bool(r.get("isHiring")))
            ]
            if sort_by == "hiring_newest":
                pool.sort(key=_batch_sort_key, reverse=True)
            elif sort_by == "newest":
                pool.sort(key=lambda r: _batch_sort_key(r)[1], reverse=True)
            selected = pool[:limit]

        selected_count = len(selected)
        print(f"[2/3] Running LiteLLM Sub-Agents + ats-scrapers on {selected_count} startups (sort={sort_by}, hiring_only={hiring_only})...")
        sem = asyncio.Semaphore(1)
        ok_results: list[dict[str, Any]] = []

        for idx, row in enumerate(selected, 1):
            if idx > 1 and (time.time() - t0) > 1440.0:
                print(f"[budget] Stopping before startup {idx}/{selected_count} to preserve completed rows before workflow timeout.")
                break
            res = await process_single_startup(sem, toolkit, row)
            if "startup" in res:
                db.upsert_batch("startups", [res["startup"]], on_conflict="domain")
                db.upsert_batch("founders", res["founders"], on_conflict="startup_domain,name_key")
                db.upsert_batch("jobs", res["jobs"], on_conflict="global_id")
                db.upsert_batch("ats_review_queue", res["reviews"], on_conflict="startup_domain,candidate_ats,candidate_slug")
                db.upsert_batch("source_snapshots", [res["snapshot"]], on_conflict="entity_type,entity_id,source_name")
                ok_results.append(res)
                total_startups += 1
                total_founders += len(res["founders"])
                total_jobs += len(res["jobs"])
                total_reviews += len(res["reviews"])
                if res["startup"].get("ats_provider"):
                    total_boards += 1
            elif "failed_domain" in res:
                failed_domains.append(res["failed_domain"])

        summary = telemetry.summary()
        if failed_domains:
            summary = f"skipped_failed={failed_domains[:10]} | {summary}"[:900]
        run_status = "success"
        if selected_count > 0 and len(ok_results) == 0:
            run_status = "failed"
        elif failed_domains or telemetry.llm_failed > 0 or telemetry.tool_errors:
            run_status = "partial_failure"

        print(
            f"[3/3] Done in {time.time() - t0:.1f}s -> status={run_status} | "
            f"{total_startups}/{selected_count} startups | {total_founders} founders | {total_jobs} jobs | {total_reviews} review_queue"
        )
        print(f"[telemetry] {summary}")

        report_dict = telemetry.to_report_dict()

        db.finish_run(
            db_run_id,
            t0,
            run_status,
            startups_synced=total_startups,
            founders_synced=total_founders,
            boards_polled=total_boards,
            jobs_opened=total_jobs,
            notes=summary,
            run_report=report_dict,
        )

        await dispatch_run_notifications(
            cfg=cfg,
            workflow_name="discover_daily",
            status=run_status,
            started_ts=t0,
            started_at_iso=started_at_iso,
            telemetry=telemetry,
            metrics={
                "startups_target": selected_count,
                "startups_synced": total_startups,
                "startups_failed": len(failed_domains),
                "founders_synced": total_founders,
                "boards_polled": total_boards,
                "jobs_opened": total_jobs,
                "review_queue": total_reviews,
            },
        )

        if run_status == "failed":
            raise RuntimeError(f"All LLM calls failed ({summary})")
    except Exception as exc:
        db.finish_run(
            db_run_id,
            t0,
            "failed",
            notes=f"{type(exc).__name__}: {str(exc)[:300]} | {telemetry.summary()}"[:900],
            run_report=telemetry.to_report_dict(),
        )
        if "All LLM calls failed" not in str(exc):
            await dispatch_run_notifications(
                cfg=cfg,
                workflow_name="discover_daily",
                status="failed",
                started_ts=t0,
                started_at_iso=started_at_iso,
                telemetry=telemetry,
                metrics={
                    "startups_target": selected_count,
                    "startups_synced": total_startups,
                    "startups_failed": len(failed_domains),
                    "founders_synced": total_founders,
                    "boards_polled": total_boards,
                    "jobs_opened": total_jobs,
                    "review_queue": total_reviews,
                },
                fatal_error=f"{type(exc).__name__}: {str(exc)[:240]}",
            )
        raise
    finally:
        await toolkit.aclose()
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="System 1: Daily Startup Discovery")
    parser.add_argument("--limit", type=int, default=20, help="Number of new YC startups to process")
    parser.add_argument("--slugs", type=str, default="", help="Optional comma-separated YC slugs")
    parser.add_argument("--sort", choices=["hiring_newest", "newest", "oldest"], default="hiring_newest")
    parser.add_argument("--hiring-only", action="store_true", help="Filter to yc-oss isHiring=True startups only")
    args = parser.parse_args()

    slug_list = [s.strip() for s in args.slugs.split(",") if s.strip()] if args.slugs else None
    asyncio.run(run_discovery(args.limit, slug_list, args.sort, args.hiring_only))


if __name__ == "__main__":
    main()
