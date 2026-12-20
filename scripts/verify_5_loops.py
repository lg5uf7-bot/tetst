"""5-Loop Large-Data Verification & Raw-Source Audit across 100 real startups + all ATS jobs + founders."""
from __future__ import annotations

import asyncio
import json
import re
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.fetchers.web import canonical_domain, fetch_page_waterfall
from src.normalizers.ats import _finalize_job, detect_ats_from_links, fetch_ats_jobs
from src.normalizers.founders import merge_founders
from src.normalizers.startups import merge_startup, normalize_website, normalize_yc_oss
from src.pipeline import compute_field_coverage, fetch_json
from src.reporting.notify import format_run_summary_markdown
from src.schemas import FounderRecord, JobRecord, RunReport, StartupRecord
from src.synthesizer.grounded_bio import synthesize_founder_bio_if_needed, synthesize_startup_summary_if_needed

CACHE_PATH = Path("/tmp/cohort_100_raw.json")


async def enrich_founders_x_github(raw_data: dict[str, Any]) -> None:
    """Populate X (vxtwitter) + GitHub profiles for cached founders where not yet fetched."""
    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0 StartupJobsAudit/6.0"}) as client:
        sem = asyncio.Semaphore(10)

        async def _enrich_rec(r: dict[str, Any]) -> None:
            if r.get("x_raw"):
                return
            x_raw: dict[str, Any] = {}
            gh_raw: dict[str, Any] = {}
            for f in r.get("yigi_founders") or []:
                m = re.search(r"(?:twitter\.com|x\.com)/([a-zA-Z0-9_]+)", f.get("twitter") or "")
                if m:
                    h = m.group(1)
                    async with sem:
                        xd = await fetch_json(client, f"https://api.vxtwitter.com/{h}")
                        if isinstance(xd, dict) and xd.get("user_screen_name"):
                            x_raw[h] = {
                                "followers_count": xd.get("followers_count"),
                                "profile_image_url": xd.get("profile_image_url"),
                                "bio": xd.get("description"),
                                "location": xd.get("location"),
                            }
                        ghd = await fetch_json(client, f"https://api.github.com/users/{h}", headers={"User-Agent": "startup-jobs-v6"})
                        if isinstance(ghd, dict) and ghd.get("login"):
                            gh_raw[h] = ghd
            r["x_raw"] = x_raw
            r["gh_raw"] = gh_raw

        await asyncio.gather(*(_enrich_rec(r) for r in raw_data["records"]))
    CACHE_PATH.write_text(json.dumps(raw_data))


async def run_audit_and_synthesis(raw_data: dict[str, Any], synthesize_missing: bool = True) -> dict[str, Any]:
    records = raw_data["records"]
    startups: list[StartupRecord] = []
    jobs: list[JobRecord] = []
    founders: list[FounderRecord] = []

    misses: dict[str, list[str]] = {
        "ats_true_embed_missed": [],
        "salary_true_missed": [],
        "workplace_true_missed": [],
        "role_family_needs_jevos": [],
        "seniority_needs_jevos": [],
        "workplace_needs_jevos": [],
        "location_empty": [],
        "founder_bio_empty_after_synth": [],
        "startup_desc_empty": [],
    }

    async with httpx.AsyncClient() as client:
        for r in records:
            yc_norm = normalize_yc_oss(r["yc"])
            web_norm = normalize_website(r["web"]) if r["web"].get("ok") else None
            s = merge_startup(yc_norm, web=web_norm)

            prov = r["ats_detected"]["provider"]
            slug = r["ats_detected"]["slug"]
            if prov and r["ats_detected"]["status"] == 200:
                s.ats_provider = prov
                s.ats_board_slug = slug
                s.careers_type = "ats_api"
            elif not prov:
                blob = (r["web"].get("raw_html") or "") + " " + ((r.get("careers_probe") or {}).get("raw_html") or "")
                p_re, s_re = detect_ats_from_links((r["web"].get("links") or []) + ((r.get("careers_probe") or {}).get("links") or []), blob)
                if p_re:
                    misses["ats_true_embed_missed"].append(f"{s.domain} -> {p_re}:{s_re}")

            if synthesize_missing:
                s = await synthesize_startup_summary_if_needed(client, s)
            if not s.description:
                misses["startup_desc_empty"].append(s.domain)
            startups.append(s)

            for jd in r["ats_jobs"]:
                j = _finalize_job(
                    ats=jd["ats_type"], slug=jd["ats_slug"], domain=jd["startup_domain"], ats_id=jd["ats_id"],
                    title=jd["title"], url=jd["url"], apply_url=jd["apply_url"],
                    dept=jd.get("department"), team=jd.get("team"), emp_type=jd.get("employment_type"),
                    loc=jd.get("location_raw"), country_raw=jd.get("country_iso"), region=jd.get("region"),
                    raw_wp=jd.get("workplace_type") if jd.get("field_sources", {}).get("workplace_type") == "code_ats" else None,
                    is_remote=jd.get("is_remote"),
                    sal_min=jd.get("salary_min"), sal_max=jd.get("salary_max"), curr=jd.get("salary_currency"),
                    posted_at=jd.get("posted_at"), desc=jd.get("description_plain") or "",
                )
                jobs.append(j)
                dl = (j.description_plain or "").lower()
                if j.salary_status == "not_listed":
                    # Check true salary miss (actual salary phrase with money amount, not 401k/market size)
                    if re.search(r"(salary|compensation|pay range|ote)\s*(?:is|of|:)?\s*(\$|€|£)\s*\d{2,3}[,\.]\d{3}", dl):
                        misses["salary_true_missed"].append(f"{j.global_id}: {j.title}")
                if not j.workplace_type:
                    misses["workplace_needs_jevos"].append(f"{j.global_id}: {j.title}")
                    if any(k in dl for k in ("fully remote", "remote first", "remote-first", "in-office", "on-site")):
                        misses["workplace_true_missed"].append(f"{j.global_id}: {j.title}")
                if not j.role_family:
                    misses["role_family_needs_jevos"].append(f"{j.title} (dept={j.department})")
                if not j.seniority:
                    misses["seniority_needs_jevos"].append(j.title)
                if not j.location_raw:
                    misses["location_empty"].append(j.global_id)

            fs = merge_founders(s.domain, s.name, yigi_founders=r["yigi_founders"], x_by_handle=r.get("x_raw"), gh_by_handle=r.get("gh_raw"))
            for i, f in enumerate(fs):
                if synthesize_missing:
                    ev = {"x_bio": (r.get("x_raw") or {}).get(f.x_handle or "", {}).get("bio")} if f.x_handle else None
                    fs[i] = await synthesize_founder_bio_if_needed(client, f, s.name, extra_evidence=ev)
                if not fs[i].bio:
                    misses["founder_bio_empty_after_synth"].append(f"{s.domain}:{fs[i].full_name}")
            founders.extend(fs)

    cov = compute_field_coverage(startups, jobs, founders)
    bio_sources = dict(Counter(f.bio_source for f in founders))
    report = RunReport(
        workflow_name="verify_5_loops_100_cohort",
        status="success",
        startups_total=len(startups),
        jobs_total=len(jobs),
        founders_total=len(founders),
        source_hits={"yc_oss": 100, "yigi": sum(1 for r in records if r["yigi_founders"]), "x_vxtwitter": sum(len(r.get("x_raw") or {}) for r in records), "github": sum(len(r.get("gh_raw") or {}) for r in records)},
        ats_providers=dict(Counter(s.ats_provider for s in startups if s.ats_provider)),
        coverage_pct=cov,
        finished_at=datetime.now(timezone.utc),
    )
    return {
        "report_md": format_run_summary_markdown(report),
        "coverage_pct": cov,
        "bio_sources": bio_sources,
        "miss_counts": {k: len(v) for k, v in misses.items()},
        "miss_samples": {k: v[:10] for k, v in misses.items()},
    }


async def main() -> None:
    raw_data = json.loads(CACHE_PATH.read_text())
    print("Enriching X (vxtwitter) + GitHub for cached founders...")
    await enrich_founders_x_github(raw_data)
    res = await run_audit_and_synthesis(raw_data, synthesize_missing=True)
    print(res["report_md"])
    print("\nBio sources:", json.dumps(res["bio_sources"], indent=2))
    print("\nMiss counts:", json.dumps(res["miss_counts"], indent=2))
    print("\nMiss samples:", json.dumps(res["miss_samples"], indent=2))


if __name__ == "__main__":
    asyncio.run(main())
