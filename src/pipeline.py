"""Main v6 Startup Jobs Pipeline Orchestrator:
- Full source waterfalls: YC-OSS, Yigi, WaaS meta (ATS/founders only), Product Hunt Atom, Website, GitHub, SEC Form D, Wikidata, X, Tavily/Exa
- Incremental due-date (web 7d / ATS 12h) & content_hash skip logic
- Automated Accuracy vs. Coverage + API/LLM Diagnostics + Gains/Misses .zip Bundle
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from src.db.supabase_client import SupabaseRepo
from src.evaluation.metrics import evaluate_automated_benchmark
from src.fetchers.web import (
    canonical_domain,
    fetch_page_waterfall,
    fetch_sec_form_d_for_company,
    fetch_waas_company_meta,
    fetch_wikidata_id,
    tavily_search,
)
from src.models_client.hf_spaces import SpecialistModelClient
from src.normalizers.ats import detect_ats_from_links, fetch_ats_jobs, parse_markdown_careers
from src.normalizers.deals import discover_daily_deals
from src.normalizers.events import discover_daily_events
from src.normalizers.founders import merge_founders
from src.normalizers.news import discover_daily_news
from src.normalizers.startups import (
    merge_startup,
    normalize_github_org,
    normalize_producthunt_atom,
    normalize_website,
    normalize_yc_oss,
    parse_sec_form_d_xml,
)
from src.reporting.notify import export_run_zip_bundle, format_run_summary_markdown, log_to_notion, send_telegram_report
from src.schemas import FounderRecord, JobRecord, RunReport, StartupOutcome, StartupRecord
from src.synthesizer.grounded_bio import synthesize_founder_bio_if_needed, synthesize_startup_summary_if_needed


def _github_headers() -> dict[str, str]:
    h = {"User-Agent": "startup-jobs-v6"}
    tok = os.getenv("GITHUB_TOKEN")
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


async def fetch_json(client: httpx.AsyncClient, url: str, headers: dict[str, str] | None = None, timeout: int = 20) -> tuple[Any, int, str | None]:
    try:
        r = await client.get(url, headers=headers or {}, timeout=timeout, follow_redirects=True)
        if r.status_code == 200:
            return r.json(), 200, None
        return None, r.status_code, f"HTTP {r.status_code}"
    except Exception as exc:
        return None, 0, str(exc)[:140]


async def exa_search_mcp(client: httpx.AsyncClient, query: str, num_results: int = 3) -> tuple[list[dict[str, str]], str | None]:
    """Keyless Streamable HTTP MCP call to mcp.exa.ai with polite spacing."""
    try:
        r = await client.post(
            "https://mcp.exa.ai/mcp",
            headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "web_search_exa", "arguments": {"query": query, "numResults": num_results}},
            },
            timeout=20,
        )
        if r.status_code != 200:
            return [], f"HTTP {r.status_code}"
        for line in r.text.splitlines():
            if line.startswith("data: "):
                payload = json.loads(line[6:])
                txt = ((payload.get("result") or {}).get("content") or [{}])[0].get("text", "")
                if "exaApiKey" in txt or "rate limit" in txt.lower():
                    return [], "rate_limited"
                hits = []
                for block in txt.split("\nTitle: "):
                    u_m = re.search(r"URL:\s*(https?://\S+)", block)
                    t_m = re.search(r"Text:\s*(.+)", block, re.S)
                    if u_m:
                        hits.append({"url": u_m.group(1), "text": (t_m.group(1).strip() if t_m else "")[:500]})
                return hits, None
        return [], None
    except Exception as exc:
        return [], str(exc)[:140]


async def search_waterfall(client: httpx.AsyncClient, query: str, report: RunReport, num_results: int = 3) -> list[dict[str, str]]:
    """Tavily (keyed) -> Exa MCP (keyless throttled)."""
    if os.getenv("TAVILY_API_KEY"):
        hits, err = await tavily_search(client, query, max_results=num_results)
        report.cost.tavily_calls += 1
        report.record_api("tavily", "search", ok=bool(hits), error=err)
        if hits:
            report.bump_hit("tavily")
            return hits
    else:
        report.record_api("tavily", "search", skipped_no_key=True, note="TAVILY_API_KEY not set")

    await asyncio.sleep(0.6)
    hits, err = await exa_search_mcp(client, query, num_results=num_results)
    report.record_api("exa_mcp", "search", ok=(err is None and bool(hits)), error=err or "0_results")
    if hits:
        report.bump_hit("exa_mcp")
    return hits


def _record_scrape_cost(method: str, report: RunReport, ok: bool = True, err: str | None = None) -> None:
    report.scrape_methods[method] = report.scrape_methods.get(method, 0) + 1
    report.record_api(method, "scraper", ok=ok, error=err)
    if method == "jina":
        report.cost.jina_calls += 1
    elif method == "tinyfish":
        report.cost.tinyfish_calls += 1
        report.cost.paid_scraper_calls += 1
    elif method in ("webscrapingapi", "firecrawl"):
        report.cost.paid_scraper_calls += 1


def _init_environment_diagnostics(report: RunReport, models: SpecialistModelClient) -> None:
    """Ensure every configured/unconfigured tool appears transparently in api_diagnostics."""
    if not models.jevos_url:
        report.record_api("jevos_v5", "specialist_model", skipped_no_key=True, note="JEVOS_SPACE_URL not set")
    if not models.gliner_url:
        report.record_api("gliner", "specialist_model", skipped_no_key=True, note="GLINER_SPACE_URL not set")
    if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_AI_STUDIO_API_KEY")):
        report.record_api("google_ai_studio", "llm", skipped_no_key=True, note="GEMINI_API_KEY not set")
    if not os.getenv("OPENROUTER_API_KEY"):
        report.record_api("openrouter", "llm", skipped_no_key=True, note="OPENROUTER_API_KEY not set")
    if not os.getenv("JINA_API_KEY"):
        report.record_api("jina_keyed", "scraper", skipped_no_key=True, note="JINA_API_KEY not set (using 20 RPM keyless r.jina.ai)")
    if not os.getenv("TINYFISH_API_KEY"):
        report.record_api("tinyfish", "scraper", skipped_no_key=True, note="TINYFISH_API_KEY not set")
    if not os.getenv("TAVILY_API_KEY"):
        report.record_api("tavily", "search", skipped_no_key=True, note="TAVILY_API_KEY not set")
    if not os.getenv("WEBSCRAPINGAPI_KEY"):
        report.record_api("webscrapingapi", "scraper", skipped_no_key=True, note="WEBSCRAPINGAPI_KEY not set")
    if not os.getenv("FIRECRAWL_API_KEY"):
        report.record_api("firecrawl", "scraper", skipped_no_key=True, note="FIRECRAWL_API_KEY not set")
    if not os.getenv("GITHUB_TOKEN"):
        report.record_api("github_auth", "source", skipped_no_key=True, note="GITHUB_TOKEN not set (60 req/hr unauthenticated limit)")


async def process_startup(
    client: httpx.AsyncClient,
    yc_raw: dict[str, Any],
    yigi_by_slug: dict[str, dict[str, Any]],
    ph_by_name: dict[str, dict[str, Any]],
    models: SpecialistModelClient,
    report: RunReport,
    existing_startup: dict[str, Any] | None = None,
    existing_job_hashes: dict[str, str] | None = None,
    existing_founder_keys: set[tuple[str, str]] | None = None,
    use_search: bool = True,
    use_secondary_apis: bool = True,
) -> tuple[StartupRecord | None, dict[str, Any] | None, list[JobRecord], list[str], list[FounderRecord]]:
    """Process one startup cleanly:
    - Returns (full_startup_upsert, ats_only_patch, changed_or_new_jobs, unchanged_job_ids, founders).
    - When web_due=False & ats_due=True, skips web/GitHub/X/SEC and emits ONLY an ats_only_patch (never overwriting enriched startup fields).
    """
    yc_norm = normalize_yc_oss(yc_raw)
    dom = yc_norm["domain"]
    slug = yc_norm.get("yc_slug") or ""
    report.bump_hit("yc_oss")
    now_iso = datetime.now(timezone.utc).isoformat()

    web_due = not existing_startup or (existing_startup.get("next_due_at") or "") <= now_iso
    ats_due = not existing_startup or (existing_startup.get("ats_next_due_at") or "") <= now_iso
    if not web_due and not ats_due:
        report.startups_skipped_fresh += 1
        return None, None, [], [], []

    # 1. Website + GitHub + Secondary APIs (only when 7d web_due is triggered!)
    web_norm: dict[str, Any] | None = None
    gh_norm: dict[str, Any] | None = None
    sec_norm: dict[str, Any] | None = None
    wd_id: str | None = None
    waas_meta: dict[str, Any] | None = None
    ph_entry = ph_by_name.get(yc_norm["name"].lower())

    if web_due:
        if yc_norm["website_url"]:
            wres = await fetch_page_waterfall(client, yc_norm["website_url"])
            if wres.get("ok"):
                web_norm = normalize_website(wres)
                report.bump_hit("website")
                _record_scrape_cost(wres.get("method", "unknown"), report, ok=True)
            else:
                report.bump_fail("website")
                report.record_api("website_direct", "scraper", ok=False, error=wres.get("method", "all_failed"))

        gh_url = (web_norm or {}).get("social_links", {}).get("github", "")
        if gh_url:
            org = gh_url.rstrip("/").split("/")[-1]
            if org and org not in ("github.com", "orgs"):
                gh_hdrs = _github_headers()
                gh_raw, st, err = await fetch_json(client, f"https://api.github.com/orgs/{org}", headers=gh_hdrs)
                if not gh_raw:
                    gh_raw, st, err = await fetch_json(client, f"https://api.github.com/users/{org}", headers=gh_hdrs)
                report.record_api("github_api", "source", ok=bool(isinstance(gh_raw, dict) and gh_raw.get("login")), error=err)
                if isinstance(gh_raw, dict) and gh_raw.get("login"):
                    repos, _, _ = await fetch_json(client, f"https://api.github.com/orgs/{org}/repos?sort=stars&per_page=3", headers=gh_hdrs)
                    top_stars = max((r.get("stargazers_count", 0) for r in (repos or []) if isinstance(r, dict)), default=0)
                    gh_norm = normalize_github_org(gh_raw, top_stars=top_stars)
                    report.bump_hit("github")

        # WaaS metadata (ATS slug + founder info ONLY — never scrapes WaaS job postings)
        if slug and yc_raw.get("isHiring"):
            waas_meta = await fetch_waas_company_meta(client, slug)
            report.record_api("waas_meta", "source", ok=bool(waas_meta), error=None if waas_meta else "no_data_page")

        if use_secondary_apis:
            sec_xml = await fetch_sec_form_d_for_company(client, yc_norm["name"])
            if sec_xml:
                try:
                    sec_norm = parse_sec_form_d_xml(sec_xml)
                    report.record_api("sec_edgar", "source", ok=True)
                except Exception as exc:
                    report.record_api("sec_edgar", "source", ok=False, error=str(exc))
            wd_id = await fetch_wikidata_id(client, dom)
            if wd_id:
                report.record_api("wikidata", "source", ok=True)

    startup = merge_startup(yc_norm, web=web_norm, gh=gh_norm, sec=sec_norm, ph=ph_entry, wd_id=wd_id)
    if existing_startup:
        if existing_startup.get("ats_provider") and not startup.ats_provider:
            startup.ats_provider = existing_startup.get("ats_provider")
            startup.ats_board_slug = existing_startup.get("ats_board_slug")
        if not web_due and existing_startup.get("liveness_status"):
            startup.liveness_status = existing_startup["liveness_status"]

    # 2. Specialist model classification + Grounded synthesis
    if startup.liveness_status != "parked" and web_due:
        if models.jevos_url:
            prev_cat = startup.primary_category
            startup = await models.classify_startup(client, startup)
            ok_j = startup.primary_category != prev_cat or startup.classification_confidence is not None
            report.record_api("jevos_v5", "specialist_model", ok=ok_j, error=None if ok_j else "empty_or_timeout")
            report.model_calls["jevos"] = report.model_calls.get("jevos", 0) + 1
            report.cost.jevos_calls += 1
        before_src = startup.description_source
        startup = await synthesize_startup_summary_if_needed(client, startup)
        if startup.description_source != before_src and "ai_synthesized" in startup.description_source:
            report.model_calls["grounded_synth"] = report.model_calls.get("grounded_synth", 0) + 1
            if "aistudio" in startup.description_source:
                report.record_api("google_ai_studio", "llm", ok=True)
                report.cost.aistudio_calls += 1
                report.cost.aistudio_tokens += 450
            else:
                report.record_api("openrouter", "llm", ok=True)
                report.cost.openrouter_calls += 1
                report.cost.openrouter_tokens += 450
                report.cost.estimated_cost_usd = round(report.cost.estimated_cost_usd + 0.0002, 5)

    # 3. Discover ATS board & poll FULL board (runs when ats_due is True)
    jobs: list[JobRecord] = []
    changed_jobs: list[JobRecord] = []
    unchanged_job_ids: list[str] = []
    why_no_jobs: str | None = None
    if startup.liveness_status == "parked":
        why_no_jobs = "parked_domain"
    elif ats_due:
        prov = startup.ats_provider
        ats_slug = startup.ats_board_slug

        if not prov:
            links = [*((web_norm or {}).get("links") or []), *((waas_meta or {}).get("links") or [])]
            raw_html = (web_norm or {}).get("raw_html") or ""
            prov, ats_slug = detect_ats_from_links(links, raw_html)

        if not prov and web_norm:
            for c_url in web_norm.get("career_links") or [f"https://{dom}/careers", f"https://{dom}/jobs"]:
                cres = await fetch_page_waterfall(client, c_url)
                if cres.get("ok"):
                    _record_scrape_cost(cres.get("method", "unknown"), report, ok=True)
                    prov, ats_slug = detect_ats_from_links(cres.get("links") or [], cres.get("raw_html") or "")
                    if prov:
                        startup.careers_url = c_url
                        break
                    if cres.get("clean_text"):
                        jobs = parse_markdown_careers(cres["clean_text"], dom, c_url)
                        if jobs:
                            startup.careers_type = "custom_careers"
                            startup.careers_url = c_url
                            report.ats_providers["custom_careers"] = report.ats_providers.get("custom_careers", 0) + len(jobs)
                            break

        if not prov and not jobs and use_search:
            hits = await search_waterfall(
                client,
                f'"{startup.name}" careers OR jobs (ashbyhq OR greenhouse OR lever OR workable OR rippling OR myworkdayjobs OR pinpointhq OR dover)',
                report,
            )
            prov, ats_slug = detect_ats_from_links([h["url"] for h in hits], "")

        if prov and ats_slug:
            status_code, jobs = await fetch_ats_jobs(client, dom, prov, ats_slug)
            report.record_api(f"ats:{prov}", "source", ok=(status_code == 200), error=None if status_code == 200 else f"HTTP {status_code}")
            if status_code == 200:
                startup.ats_provider = prov
                startup.ats_board_slug = ats_slug
                startup.careers_type = "ats_api"
                startup.ats_confidence = 95
                report.ats_providers[prov] = report.ats_providers.get(prov, 0) + len(jobs)
                if not jobs:
                    why_no_jobs = f"ats_{prov}_0_open_roles"
            else:
                report.bump_fail(f"ats:{prov}")
                why_no_jobs = f"ats_{prov}_http_{status_code}"
        elif not jobs:
            why_no_jobs = "no_ats_found_in_web_waas_careers_search"

        startup.open_jobs_count = len(jobs)

        if jobs:
            known_hashes = existing_job_hashes or {}
            for j in jobs:
                prev_h = known_hashes.get(j.global_id)
                if prev_h == j.content_hash:
                    report.jobs_skipped_unchanged += 1
                    unchanged_job_ids.append(j.global_id)
                else:
                    changed_jobs.append(j)
                    if prev_h is None:
                        report.jobs_gained += 1
                    else:
                        report.jobs_updated += 1

            if models.jevos_url and changed_jobs:
                for j in changed_jobs:
                    if not (j.role_family and j.seniority and j.workplace_type):
                        await models.enrich_unresolved_job(client, j)
                        report.record_api("jevos_v5", "specialist_model", ok=(j.classification_confidence is not None))
                        report.model_calls["jevos"] = report.model_calls.get("jevos", 0) + 1
                        report.cost.jevos_calls += 1
            if models.gliner_url and changed_jobs:
                await models.extract_jobs_skills(client, changed_jobs, startup.name)
                report.record_api("gliner", "specialist_model", ok=True)
                report.model_calls["gliner"] = report.model_calls.get("gliner", 0) + 1
                report.cost.gliner_batches += 1

    # 4. Founders waterfall (only when 7d web_due is triggered)
    founders: list[FounderRecord] = []
    why_no_founders: str | None = None
    if web_due:
        yigi_entry = yigi_by_slug.get(dom) or yigi_by_slug.get(slug) or {}
        yigi_founders = yigi_entry.get("founders") or []
        waas_founders = (waas_meta or {}).get("founders") or []
        sec_persons = (sec_norm or {}).get("related_persons") or []

        x_map: dict[str, dict[str, Any]] = {}
        gh_map: dict[str, dict[str, Any]] = {}
        gh_hdrs = _github_headers()
        for yf in yigi_founders:
            tw = yf.get("twitter") or ""
            m = re.search(r"(?:twitter\.com|x\.com)/([a-zA-Z0-9_]+)", tw)
            if m:
                h = m.group(1)
                await asyncio.sleep(0.35)
                xd, xst, xerr = await fetch_json(client, f"https://api.vxtwitter.com/{h}", headers={"User-Agent": "StartupJobsV6/1.0"})
                is_x_ok = bool(isinstance(xd, dict) and (xd.get("screen_name") or xd.get("user_screen_name") or xd.get("id")))
                report.record_api("x_vxtwitter", "source", ok=is_x_ok, error=xerr or (None if is_x_ok else "missing_profile_fields"))
                if is_x_ok:
                    x_map[h] = {
                        "followers_count": xd.get("followers_count"),
                        "profile_image_url": xd.get("profile_image_url"),
                        "bio": xd.get("description"),
                        "location": xd.get("location"),
                    }
                    report.bump_hit("x_vxtwitter")
                ghd, _, _ = await fetch_json(client, f"https://api.github.com/users/{h}", headers=gh_hdrs)
                if isinstance(ghd, dict) and ghd.get("login"):
                    gh_map[h] = ghd

        founders = merge_founders(
            dom, startup.name,
            yigi_founders=yigi_founders,
            waas_founders=waas_founders,
            sec_persons=sec_persons,
            x_by_handle=x_map,
            gh_by_handle=gh_map,
        )
        if not founders:
            why_no_founders = "no_founders_in_yigi_waas_or_sec"
        else:
            if models.gliner_url:
                await models.extract_founders_entities(client, founders, startup.name)
                report.record_api("gliner", "specialist_model", ok=True)
                report.model_calls["gliner"] = report.model_calls.get("gliner", 0) + 1
                report.cost.gliner_batches += 1
            for i, f in enumerate(founders):
                ev = {"x_bio": x_map.get(f.x_handle or "", {}).get("bio")} if f.x_handle else None
                prev_src = f.bio_source
                founders[i] = await synthesize_founder_bio_if_needed(client, f, startup.name, extra_evidence=ev)
                if founders[i].bio_source != prev_src and "ai_synthesized" in founders[i].bio_source:
                    report.model_calls["grounded_synth"] = report.model_calls.get("grounded_synth", 0) + 1
                    if "aistudio" in founders[i].bio_source:
                        report.record_api("google_ai_studio", "llm", ok=True)
                        report.cost.aistudio_calls += 1
                        report.cost.aistudio_tokens += 350
                    else:
                        report.record_api("openrouter", "llm", ok=True)
                        report.cost.openrouter_calls += 1
                        report.cost.openrouter_tokens += 350
                        report.cost.estimated_cost_usd = round(report.cost.estimated_cost_usd + 0.00015, 5)

    is_new_startup = existing_startup is None
    if is_new_startup:
        report.startups_gained += 1
    known_hashes = existing_job_hashes or {}
    s_jobs_gained = sum(1 for j in jobs if j.global_id not in known_hashes)
    s_jobs_updated = sum(1 for j in jobs if j.global_id in known_hashes and known_hashes[j.global_id] != j.content_hash)
    known_f = existing_founder_keys or set()
    s_founders_gained = sum(1 for f in founders if (f.startup_domain, f.name_key) not in known_f)
    report.founders_gained += s_founders_gained

    report.startup_outcomes.append(StartupOutcome(
        domain=startup.domain,
        name=startup.name,
        is_new=is_new_startup,
        ats_provider=startup.ats_provider,
        careers_type=startup.careers_type,
        jobs_found=len(jobs),
        jobs_gained=s_jobs_gained,
        jobs_updated=s_jobs_updated,
        founders_found=len(founders),
        founders_gained=s_founders_gained,
        why_no_jobs=why_no_jobs if not jobs else None,
        why_no_founders=why_no_founders if web_due else None,
        sources_used=startup.data_sources,
    ))

    if web_due:
        return startup, None, changed_jobs, unchanged_job_ids, founders
    ats_patch = {
        "domain": startup.domain,
        "ats_provider": startup.ats_provider,
        "ats_board_slug": startup.ats_board_slug,
        "careers_type": startup.careers_type,
        "liveness_status": startup.liveness_status,
        "open_jobs_count": startup.open_jobs_count,
        "active_job_ids": {j.global_id for j in jobs},
    }
    return None, ats_patch, changed_jobs, unchanged_job_ids, []


def compute_field_coverage(startups: list[StartupRecord], jobs: list[JobRecord], founders: list[FounderRecord]) -> dict[str, float]:
    cov: dict[str, float] = {}
    if startups:
        n = len(startups)
        cov["startup_description_pct"] = round(100 * sum(1 for s in startups if s.description) / n, 1)
        cov["startup_ats_detected_pct"] = round(100 * sum(1 for s in startups if s.ats_provider) / n, 1)
    if jobs:
        n = len(jobs)
        cov["job_description_plain_pct"] = round(100 * sum(1 for j in jobs if j.description_plain) / n, 1)
        cov["job_location_pct"] = round(100 * sum(1 for j in jobs if j.location_raw) / n, 1)
        cov["job_role_family_pct"] = round(100 * sum(1 for j in jobs if j.role_family) / n, 1)
        cov["job_seniority_pct"] = round(100 * sum(1 for j in jobs if j.seniority) / n, 1)
        cov["job_workplace_pct"] = round(100 * sum(1 for j in jobs if j.workplace_type) / n, 1)
        cov["job_salary_listed_pct"] = round(100 * sum(1 for j in jobs if j.salary_status == "listed") / n, 1)
        cov["job_salary_tagged_pct"] = round(100 * sum(1 for j in jobs if j.salary_status in ("listed", "not_listed")) / n, 1)
    if founders:
        n = len(founders)
        cov["founder_bio_pct"] = round(100 * sum(1 for f in founders if f.bio) / n, 1)
    return cov


def select_due_cohort(
    candidates: list[dict[str, Any]],
    existing_startups: dict[str, dict[str, Any]],
    limit: int,
    now_iso: str | None = None,
    discovery_only: bool = False,
) -> tuple[list[dict[str, Any]], int]:
    """Prioritize:
    1) Never-seen / New startups (hiring=True first)
    2) If discovery_only=False: Due existing startups (oldest ats_next_due_at / next_due_at <= now first)
    Skips fresh (or all existing when discovery_only=True) without wasting `limit` slots.
    """
    ts = now_iso or datetime.now(timezone.utc).isoformat()
    new_items: list[dict[str, Any]] = []
    due_items: list[tuple[str, dict[str, Any]]] = []
    fresh_skipped = 0

    for c in candidates:
        dom = canonical_domain(c.get("website") or "")
        ex = existing_startups.get(dom)
        if not ex:
            new_items.append(c)
            continue
        if discovery_only:
            fresh_skipped += 1
            continue
        nd = ex.get("next_due_at") or ""
        ad = ex.get("ats_next_due_at") or ""
        if nd <= ts or ad <= ts:
            due_key = min(nd or ts, ad or ts)
            due_items.append((due_key, c))
        else:
            fresh_skipped += 1

    new_items.sort(key=lambda x: (0 if x.get("isHiring") else 1))
    due_items.sort(key=lambda pair: pair[0])
    ordered = new_items if discovery_only else (new_items + [c for _, c in due_items])
    return ordered[:limit], fresh_skipped


async def run_pipeline(
    limit: int = 25,
    mode: str = "dry_run",
    use_search: bool = True,
    discovery_only: bool | None = None,
) -> tuple[RunReport, list[StartupRecord], list[JobRecord], list[FounderRecord]]:
    if discovery_only is None:
        discovery_only = os.getenv("PIPELINE_DISCOVERY_ONLY", "1") != "0"
    report = RunReport(workflow_name=f"v6_{mode}")
    models = SpecialistModelClient()
    _init_environment_diagnostics(report, models)
    repo = SupabaseRepo(dry_run=(mode == "dry_run"))

    async with httpx.AsyncClient(headers={"User-Agent": "Mozilla/5.0 StartupJobsV6/1.0"}) as client:
        yc_all, _, yc_err = await fetch_json(client, "https://yc-oss.github.io/api/companies/all.json")
        report.record_api("yc_oss", "source", ok=bool(yc_all), error=yc_err)
        yc_all = yc_all or []

        yigi_list, _, yigi_err = await fetch_json(client, "https://cdn.jsdelivr.net/gh/yigitmeteozcan/startups@main/data/by-source/yc.json")
        report.record_api("yc_yigi", "source", ok=bool(yigi_list), error=yigi_err)
        yigi_list = yigi_list or []
        yigi_by_slug: dict[str, dict[str, Any]] = {}
        for item in yigi_list:
            if not isinstance(item, dict):
                continue
            d = canonical_domain(item.get("website") or "")
            su = (item.get("sourceUrl") or "").rstrip("/").split("/")[-1].lower()
            if d:
                yigi_by_slug[d] = item
            if su:
                yigi_by_slug[su] = item

        ph_by_name: dict[str, dict[str, Any]] = {}
        try:
            phr = await client.get("https://www.producthunt.com/feed", timeout=12)
            if phr.status_code == 200 and b"<entry" in phr.content:
                for p in normalize_producthunt_atom(phr.content):
                    if p.get("title"):
                        ph_by_name[p["title"].split("—")[0].strip().lower()] = p
                report.record_api("producthunt_atom", "source", ok=True)
            else:
                report.record_api("producthunt_atom", "source", ok=False, error=f"HTTP {phr.status_code}")
        except Exception as exc:
            report.record_api("producthunt_atom", "source", ok=False, error=str(exc))

        existing_startups, existing_job_hashes, existing_founder_keys = await repo.fetch_existing_state(client)
        existing_news_urls, existing_deal_urls, existing_event_urls = await repo.fetch_existing_feed_urls(client)

        candidates = [c for c in yc_all if isinstance(c, dict) and c.get("status") == "Active" and canonical_domain(c.get("website") or "")]
        known_domains = set(existing_startups.keys()) | {canonical_domain(c.get("website") or "") for c in candidates}
        name_to_domain = {str(c.get("name", "")).strip().lower(): canonical_domain(c.get("website") or "") for c in candidates if c.get("name")}
        for dom_k, s_row in existing_startups.items():
            if s_row.get("name"):
                name_to_domain[str(s_row["name"]).strip().lower()] = dom_k

        # Daily Discovery for News, Deals & Events (high quality, zero duplicates)
        daily_news, _ = await discover_daily_news(
            client, report, known_domains=known_domains, name_to_domain=name_to_domain, existing_urls=existing_news_urls
        )
        daily_deals, ftw_hints = await discover_daily_deals(
            client, report, daily_news, known_domains=known_domains, name_to_domain=name_to_domain, existing_urls=existing_deal_urls
        )
        daily_events = await discover_daily_events(client, report, existing_urls=existing_event_urls)

        # Inject newly discovered funded operating startups (from FundedThisWeek) if not yet in YC candidates
        for h in ftw_hints:
            h_dom = h.get("domain") or ""
            if h_dom and h_dom not in known_domains:
                known_domains.add(h_dom)
                candidates.insert(0, {
                    "name": h["name"],
                    "website": h["website"],
                    "one_liner": h.get("summary") or "",
                    "isHiring": bool(h.get("ats_provider") or h.get("careers_url")),
                    "status": "Active",
                })

        cohort, fresh_skipped = select_due_cohort(candidates, existing_startups, limit, discovery_only=discovery_only)
        report.startups_skipped_fresh = fresh_skipped

        full_startups: list[StartupRecord] = []
        ats_only_patches: list[dict[str, Any]] = []
        changed_jobs: list[JobRecord] = []
        unchanged_job_ids: list[str] = []
        all_founders: list[FounderRecord] = []
        active_ids_by_board: dict[tuple[str, str], set[str]] = {}

        sem = asyncio.Semaphore(4)
        async def _worker(yc_item: dict[str, Any]) -> None:
            async with sem:
                dom = canonical_domain(yc_item.get("website") or "")
                s, ats_p, ch_jobs, unch_ids, fs = await process_startup(
                    client, yc_item, yigi_by_slug, ph_by_name, models, report,
                    existing_startup=existing_startups.get(dom),
                    existing_job_hashes=existing_job_hashes,
                    existing_founder_keys=existing_founder_keys,
                    use_search=use_search,
                )
                if s is not None:
                    full_startups.append(s)
                    if s.ats_provider and s.careers_type == "ats_api":
                        b = active_ids_by_board.setdefault((s.domain, s.ats_provider), set())
                        b.update(j.global_id for j in ch_jobs)
                        b.update(unch_ids)
                if ats_p is not None:
                    ats_only_patches.append(ats_p)
                    if ats_p.get("ats_provider") and ats_p.get("careers_type") == "ats_api":
                        active_ids_by_board.setdefault((ats_p["domain"], ats_p["ats_provider"]), set()).update(ats_p.get("active_job_ids") or set())
                changed_jobs.extend(ch_jobs)
                unchanged_job_ids.extend(unch_ids)
                all_founders.extend(fs)

        await asyncio.gather(*(_worker(c) for c in cohort))

        if mode != "dry_run" and not discovery_only:
            for (dom_k, prov_k), active_ids in active_ids_by_board.items():
                report.jobs_closed_detected += await repo.reconcile_closed_jobs(client, dom_k, prov_k, active_ids)

        report.startups_total = len(full_startups) + len(ats_only_patches)
        report.jobs_total = len(changed_jobs) + len(unchanged_job_ids)
        report.founders_total = len(all_founders)
        report.review_queue_count = sum(1 for x in [*full_startups, *changed_jobs, *all_founders] if x.classification_route == "review")
        report.coverage_pct = compute_field_coverage(full_startups, changed_jobs, all_founders)
        report.accuracy_metrics = evaluate_automated_benchmark(changed_jobs)
        report.finished_at = datetime.now(timezone.utc)
        report.duration_seconds = round((report.finished_at - report.started_at).total_seconds(), 2)
        report.status = "success" if not report.errors else "partial"

        export_run_zip_bundle(report, full_startups, changed_jobs, all_founders)
        await repo.persist_batch(
            client,
            full_startups,
            ats_only_patches,
            changed_jobs,
            unchanged_job_ids,
            all_founders,
            report,
            news=daily_news,
            deals=daily_deals,
            events=daily_events,
        )
        if mode != "dry_run":
            await send_telegram_report(client, report)
            await log_to_notion(client, report)
        else:
            report.record_api("supabase", "db", skipped_no_key=True, note="dry_run mode (no live DB writes)")
            report.record_api("telegram", "notify", skipped_no_key=True, note="dry_run mode")
            report.record_api("notion", "notify", skipped_no_key=True, note="dry_run mode")
            export_run_zip_bundle(report, full_startups, changed_jobs, all_founders)

        return report, full_startups, changed_jobs, all_founders


if __name__ == "__main__":
    lim = int(os.getenv("PIPELINE_LIMIT", "15"))
    md = os.getenv("PIPELINE_MODE", "dry_run")
    rep, _, _, _ = asyncio.run(run_pipeline(limit=lim, mode=md))
    print(format_run_summary_markdown(rep))
