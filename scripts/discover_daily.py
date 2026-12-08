"""System 1: Daily Discovery & Specialist Sub-Agent Enrichment Pipeline (v3.2).

Usage:
  python scripts/discover_daily.py --limit 20 --hiring-only --mode both
  python scripts/discover_daily.py --limit 20 --mode csv
  python scripts/discover_daily.py --slugs posthog,supabase,resend,vanta,stripe --mode both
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
    run_ats_careers_agent,
    run_founders_ceo_agent,
    run_startup_classifier_agent,
)
from src.ats_engine import detect_ats_deterministic, normalize_ats_jobs
from src.config import build_fallback_model, get_settings
from src.free_tools import FreeToolkit, clean_domain, sha256_text
from src.supabase_client import SupabaseREST, export_csvs


def _batch_sort_key(row: dict[str, Any]) -> tuple[int, int]:
    """Extract (isHiring, batch_year) so active hiring newest startups run first."""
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
        name = (yc_row.get("name") or "").strip()
        website = (yc_row.get("website") or "").strip()
        domain = clean_domain(website)
        yc_slug = (yc_row.get("slug") or "").strip()
        if not website.startswith("http"):
            website = f"https://{domain}"

        yc_dp_task = toolkit.fetch_yc_data_page(yc_slug)
        home_task = toolkit.fetch_site_local(website)
        about_task = toolkit.fetch_site_local(f"https://{domain}/about")
        team_task = toolkit.fetch_site_local(f"https://{domain}/team")
        wiki_task = toolkit.fetch_wikipedia_founders(name, domain)

        yc_dp, home_data, about_data, team_data, wiki_people = await asyncio.gather(
            yc_dp_task, home_task, about_task, team_task, wiki_task
        )

        gh_cand = ""
        if yc_dp.get("github_url"):
            gh_cand = yc_dp["github_url"].rstrip("/").split("/")[-1]
        elif home_data.get("github_org"):
            gh_cand = home_data["github_org"]
        else:
            gh_cand = domain.split(".")[0]
        gh_data = await toolkit.fetch_github_org(gh_cand, domain)

        seed = {
            "domain": domain,
            "name": name,
            "yc_slug": yc_slug,
            "yc_batch": yc_dp.get("batch_name") or yc_row.get("batch") or "",
            "one_liner": (yc_row.get("one_liner") or "").strip(),
            "description": yc_dp.get("long_description") or yc_row.get("long_description") or "",
            "tags": yc_dp.get("tags") or yc_row.get("tags") or [],
            "company_socials": yc_dp.get("company_socials") or {},
            "hq_location": yc_row.get("all_locations") or "",
            "stage": yc_row.get("stage") or "",
            "team_size": yc_dp.get("team_size") or yc_row.get("team_size"),
            "year_founded": yc_dp.get("year_founded"),
        }

        seed_people: list[dict[str, Any]] = []
        seed_people.extend(yc_dp.get("founders") or [])
        for page in (home_data, about_data, team_data):
            if page.get("ok"):
                seed_people.extend(page.get("jsonld_people") or [])
                seed_people.extend(page.get("dom_people") or [])
        seed_people.extend(wiki_people or [])

        careers_links = list(home_data.get("careers_links") or [])
        if about_data.get("ok"):
            careers_links.extend(about_data.get("careers_links") or [])
        ats_res = await detect_ats_deterministic(
            toolkit=toolkit,
            domain=domain,
            company_name=name,
            careers_urls=list(dict.fromkeys(careers_links)),
            homepage_html=home_data.get("raw_html_head", ""),
        )

        cls_task = run_startup_classifier_agent(toolkit, seed, home_data, gh_data)
        fnd_task = run_founders_ceo_agent(toolkit, domain, name, seed_people)
        if ats_res.get("status") != "verified":
            ats_task = run_ats_careers_agent(toolkit, domain, name, ats_res)
            (classified, cls_sources), founders_out, ats_res = await asyncio.gather(cls_task, fnd_task, ats_task)
        else:
            (classified, cls_sources), founders_out = await asyncio.gather(cls_task, fnd_task)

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
        chash = sha256_text(
            f"{seed['one_liner']}|{seed['description']}|{home_data.get('content_hash', '')}|{len(seed_people)}"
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

        full_description = (seed["description"] or classified.description_enriched or seed["one_liner"]).strip()
        is_oss = bool(gh_data.get("is_open_source") or classified.is_open_source)
        gh_url = gh_data.get("github_url") or (classified.social_links or {}).get("github", "")

        startup_row = {
            "domain": domain,
            "name": name,
            "website_url": website,
            "yc_slug": yc_slug,
            "yc_batch": seed["yc_batch"],
            "one_liner": seed["one_liner"],
            "description": full_description[:4000],
            "primary_category": classified.primary_category,
            "sub_categories": classified.sub_categories,
            "smart_tags": classified.smart_tags,
            "use_cases": classified.use_cases,
            "ai_tier": classified.ai_tier,
            "business_model": classified.business_model,
            "pricing_model": classified.pricing_model,
            "target_customer": classified.target_customer,
            "what_sets_it_apart": classified.what_sets_it_apart,
            "hq_location": classified.hq_location or seed["hq_location"],
            "country": classified.country,
            "funding_stage": classified.funding_stage or seed["stage"],
            "total_raised_usd": classified.total_raised_usd,
            "year_founded": seed["year_founded"],
            "team_size": seed["team_size"],
            "is_open_source": is_oss,
            "github_url": gh_url,
            "github_stars": gh_data.get("github_stars", 0),
            "social_links": classified.social_links,
            "contact_emails": classified.contact_emails,
            "tech_stack_inferred": classified.tech_stack_inferred or gh_data.get("languages", []),
            "ats_provider": ats_res.get("ats_provider"),
            "ats_board_slug": ats_res.get("ats_board_slug"),
            "ats_confidence": ats_res.get("confidence_score", 0),
            "careers_type": ats_res.get("careers_type", "unknown"),
            "careers_url": ats_res.get("careers_url", ""),
            "custom_careers_evidence": ats_res.get("custom_careers_evidence", ""),
            "liveness_status": "alive" if home_data.get("ok") else "unreachable",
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
        return {
            "startup": startup_row,
            "founders": founder_rows,
            "jobs": norm_jobs,
            "reviews": review_rows,
            "snapshot": snapshot_row,
        }


async def run_discovery(
    limit: int, slugs: list[str] | None, mode: str, out_dir: Path, sort_by: str, hiring_only: bool
) -> None:
    t0 = time.time()
    cfg = get_settings()
    fb_model, chain_labels = build_fallback_model(cfg)
    if fb_model is not None:
        print(f"[llm] Live FallbackModel chain ({len(chain_labels)} models): {' -> '.join(chain_labels)}")
    else:
        print("[llm] No GEMINI_API_KEY or OPENROUTER_API_KEY configured -> running deterministic mode only.")

    toolkit = FreeToolkit(cfg)
    db: SupabaseREST | None = None
    db_run_id: str | None = None

    if mode in ("supabase", "both"):
        if not cfg.supabase_url or not cfg.supabase_service_role_key:
            raise RuntimeError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY are required for --mode supabase/both")
        db = SupabaseREST(cfg.supabase_url, cfg.supabase_service_role_key)
        db_run_id = db.start_run("discover_daily")

    try:
        print("[1/3] Fetching YC seed catalog (yc-oss)...")
        all_yc = await toolkit.fetch_yc_oss_all()

        existing_domains: set[str] = set()
        if db is not None and not slugs:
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
                and r.get("status") not in ("Inactive", "Dead", "Acquired")
                and (not hiring_only or bool(r.get("isHiring")))
            ]
            if sort_by == "hiring_newest":
                pool.sort(key=_batch_sort_key, reverse=True)
            elif sort_by == "newest":
                pool.sort(key=lambda r: _batch_sort_key(r)[1], reverse=True)
            selected = pool[:limit]

        print(f"[2/3] Running 3 Specialist Sub-Agents + ats-scrapers on {len(selected)} startups (sort={sort_by}, hiring_only={hiring_only})...")
        sem = asyncio.Semaphore(4)
        results = await asyncio.gather(*(process_single_startup(sem, toolkit, r) for r in selected))

        startups = [x["startup"] for x in results]
        founders = [f for x in results for f in x["founders"]]
        jobs = [j for x in results for j in x["jobs"]]
        reviews = [rv for x in results for rv in x["reviews"]]
        snapshots = [x["snapshot"] for x in results]

        print(
            f"[3/3] Done in {time.time() - t0:.1f}s -> "
            f"{len(startups)} startups | {len(founders)} founders | {len(jobs)} jobs | {len(reviews)} review_queue"
        )

        if mode in ("csv", "both"):
            paths = export_csvs(out_dir, startups, founders, jobs, reviews, snapshots)
            for _, p in paths.items():
                print(f"      CSV exported: {p}")

        if db is not None:
            db.upsert_batch("startups", startups, on_conflict="domain")
            db.upsert_batch("founders", founders, on_conflict="startup_domain,name_key")
            db.upsert_batch("jobs", jobs, on_conflict="global_id")
            db.upsert_batch("ats_review_queue", reviews, on_conflict="startup_domain,candidate_ats,candidate_slug")
            db.upsert_batch("source_snapshots", snapshots, on_conflict="entity_type,entity_id,source_name")
            db.finish_run(
                db_run_id,
                t0,
                "success",
                startups_synced=len(startups),
                founders_synced=len(founders),
                boards_polled=sum(1 for s in startups if s.get("ats_provider")),
                jobs_opened=len(jobs),
            )
    except Exception as exc:
        if db is not None:
            db.finish_run(db_run_id, t0, "failed", notes=str(exc)[:500])
        raise
    finally:
        await toolkit.aclose()
        if db is not None:
            db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="System 1: Daily Startup Discovery")
    parser.add_argument("--limit", type=int, default=20, help="Number of new YC startups to process")
    parser.add_argument("--slugs", type=str, default="", help="Optional comma-separated YC slugs")
    parser.add_argument("--mode", choices=["csv", "supabase", "both"], default="csv")
    parser.add_argument("--sort", choices=["hiring_newest", "newest", "oldest"], default="hiring_newest")
    parser.add_argument("--hiring-only", action="store_true", help="Filter to yc-oss isHiring=True startups only")
    parser.add_argument("--out-dir", type=str, default="exports")
    args = parser.parse_args()

    slug_list = [s.strip() for s in args.slugs.split(",") if s.strip()] if args.slugs else None
    asyncio.run(run_discovery(args.limit, slug_list, args.mode, Path(args.out_dir), args.sort, args.hiring_only))


if __name__ == "__main__":
    main()
