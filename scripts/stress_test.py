"""Production-Scale Stress Testing, Quality Gate, Archive & Telemetry Benchmark Runner (50 -> 2,000 YC Companies)."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import random
import re
import statistics
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from archive.audit_archiver import (
    ARCHIVE_ROOT,
    R2Uploader,
    archive_company_record,
    create_run_full_archive_zip,
)
from archive.telegram_reviewer import TelegramReviewer
from extractors.deterministic import (
    classify_funding_tier,
    enrich_job_fields,
    extract_deterministic_native_jobs,
    extract_founder_bio_signals,
    extract_pricing_cues,
    is_valid_careers_page,
    parse_funding_evidence,
    sanitize_avatar_url,
    verify_linkedin_from_search,
)
from pipeline.run_v5_scale import determine_pricing_model
from pipeline.supabase_sync import (
    SupabaseREST,
    get_seen_keys_from_supabase,
    push_system1_to_supabase,
)
from quality.quality_gate import APPROVED, QUARANTINED, REJECTED, VERIFIED, VERIFIED_WITH_LIMITATIONS
from quality.staging_store import V5StagingStore
from sources.public_apis import (
    fetch_ats_board,
    fetch_waas_company,
    verify_ats_ownership,
    verify_logo_url,
)
from sources.search_corroborator import search_exa_mcp, search_waterfall
from sources.web_fetcher import ATS_URL_PATTERNS, cached_http, fetch_markdown_cascade

EXP_DIR = Path(__file__).resolve().parent.parent
STRESS_DIR = EXP_DIR / "reports" / "stress_test"
DAILY_DIR = EXP_DIR / "reports" / "daily"
STRESS_DIR.mkdir(parents=True, exist_ok=True)
DAILY_DIR.mkdir(parents=True, exist_ok=True)

PIPELINE_VERSION = "v5.4"


class ThreadSafeTelemetry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.http_codes: Counter = Counter()
        self.api_requests: int = 0
        self.exa_requests: int = 0
        self.exa_429: int = 0
        self.context_requests: int = 0
        self.timeouts: int = 0
        self.retries: int = 0
        self.processing_failures: int = 0
        self.api_errors: list[dict[str, Any]] = []
        self.latencies_ms: list[float] = []
        self.db_write_ms_total: float = 0.0

    def record_company(
        self,
        latency_ms: float,
        pages_meta: list[dict],
        exa_calls: int = 0,
        exa_429s: int = 0,
        retries: int = 0,
        failed: bool = False,
        errors: list[dict] | None = None,
    ) -> None:
        with self._lock:
            self.latencies_ms.append(latency_ms)
            self.exa_requests += exa_calls
            self.exa_429 += exa_429s
            self.retries += retries
            if failed:
                self.processing_failures += 1
            for pm in pages_meta:
                self.api_requests += 1
                code = pm.get("http_code")
                self.http_codes[str(code)] += 1
                if code == 0:
                    self.timeouts += 1
                if pm.get("provider") == "context_dev":
                    self.context_requests += 1
            if errors:
                for e in errors[:5]:
                    if len(self.api_errors) < 200:
                        self.api_errors.append(e)


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((pct / 100.0) * (len(sorted_vals) - 1)))))
    return round(sorted_vals[idx], 2)


def _extract_ats_from_hits(hits: list[dict]) -> list[dict]:
    found = []
    for h in hits:
        u = h.get("url") or ""
        for prov, pat in ATS_URL_PATTERNS:
            m = pat.search(u)
            if m:
                slug = m.group(1).strip("/")
                if slug and slug not in ("embed", "jobs", "apply", "company", "companies"):
                    found.append({"provider": prov, "slug": slug, "url": u})
    return found


def _dedup_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for j in jobs:
        k = re.sub(r"[^a-z0-9]+", " ", (j.get("title") or "").lower()).strip()
        if k and k not in seen:
            seen.add(k)
            out.append(j)
    return out


_EXA_LOCK = threading.Lock()
_LAST_EXA_TS = 0.0


def _polite_exa(query: str, num_results: int = 3, *, min_interval_s: float = 0.55) -> tuple[list[dict], bool]:
    """Keyed-first search waterfall (TinyFish -> Tavily -> Serper), falling back to rate-limited Exa MCP."""
    global _LAST_EXA_TS
    if os.getenv("TINYFISH_API_KEY") or os.getenv("TAVILY_API_KEY") or os.getenv("SERPER_API_KEY"):
        hits, hit_429, _ = search_waterfall(query, num_results=num_results)
        return hits, hit_429

    payload = {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "web_search_exa", "arguments": {"query": query, "numResults": num_results}},
    }
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "User-Agent": "v5-stress/1.0"}
    body_bytes = json.dumps(payload).encode()

    # Check disk cache first via cached_http without sleeping if already cached
    from sources.web_fetcher import CACHE_DIR
    import hashlib
    key = hashlib.sha256(f"POST:https://mcp.exa.ai/mcp:{body_bytes.decode()}".encode()).hexdigest()[:24]
    cpath = CACHE_DIR / f"{key}.json"
    if cpath.exists():
        return search_exa_mcp(query, num_results=num_results), False

    with _EXA_LOCK:
        wait = min_interval_s - (time.time() - _LAST_EXA_TS)
        if wait > 0:
            time.sleep(wait)
        _LAST_EXA_TS = time.time()

    r = cached_http("POST", "https://mcp.exa.ai/mcp", headers, body_bytes, timeout=14)
    if r["code"] == 429:
        return [], True
    if r["code"] != 200:
        return [], False
    return search_exa_mcp(query, num_results=num_results), False


def process_one_stress(c: dict[str, Any], *, run_exa: bool = True, max_exa_interval: float = 0.55) -> dict[str, Any]:
    t0 = time.time()
    errors: list[dict[str, Any]] = []
    traces: list[str] = []
    exa_calls = exa_429s = retries = 0

    name = (c.get("name") or "").strip()
    website = (c.get("website") or "").strip()
    yc_slug = (c.get("slug") or "").strip()
    batch = c.get("batch") or ""
    op_status = c.get("status") or "Active"
    dom = urllib.parse.urlparse(website).netloc.lower().lstrip("www.") if website.startswith("http") else ""

    try:
        if not website.startswith("http") or not dom:
            raw = {
                "startup": {
                    "domain": dom, "name": name, "website_url": website, "yc_slug": yc_slug,
                    "yc_batch": batch, "operational_status": op_status, "former_names": c.get("former_names") or [],
                    "home_http_code": 0, "home_provider": "failed", "home_chars": 0, "pages_meta": [],
                },
                "jobs": [], "founders": [], "rejected_ats": [], "rejected_careers_pages": [], "raw_duplicates_deduped": 0,
            }
            return {"yc_record": c, "raw": raw, "duration_ms": round((time.time() - t0) * 1000, 2), "exa_calls": 0, "exa_429s": 0, "retries": 0, "failed": False, "errors": [], "traces": []}

        home = fetch_markdown_cascade(website)
        pages = [home]
        # Skip subpage crawl & external search on dead/inactive/blocked homepages (saves bandwidth + API quota!)
        if home["http_code"] == 200 and home["provider_used"] != "failed":
            sub_urls: list[str] = []
            for lk in home["signals"].get("links") or []:
                lu = (lk.get("url") or "").split("#")[0].rstrip("/")
                if dom in lu.lower() and any(k in lu.lower() for k in ("/career", "/job", "/recruit", "/pricing")):
                    if lu not in sub_urls and lu.rstrip("/") != website.rstrip("/"):
                        sub_urls.append(lu)
            eff_dom = urllib.parse.urlparse(home.get("final_url") or website).netloc.lower().lstrip("www.") or dom
            for g in (f"https://{eff_dom}/careers", f"https://{eff_dom}/jobs", f"https://{eff_dom}/pricing"):
                if len(sub_urls) < 3 and g not in sub_urls and not any(g in u for u in sub_urls):
                    sub_urls.append(g)
            for su in sub_urls[:3]:
                pages.append(fetch_markdown_cascade(su, timeout=8))

        waas = fetch_waas_company(yc_slug) if op_status == "Active" else {"founders": [], "jobs": [], "ats_links": []}
        waas_jobs = [enrich_job_fields(j) for j in waas.get("jobs", [])]
        waas_titles = [j["title"] for j in waas_jobs]

        candidates = []
        seen_cands: set[tuple[str, str]] = set()
        for p in pages:
            for c_ats in (p["signals"].get("ats_candidates") or p["signals"].get("ats_links") or []):
                k = (c_ats["provider"], c_ats["slug"].lower())
                if k not in seen_cands:
                    seen_cands.add(k)
                    candidates.append({**c_ats, "from_own_site": True})
        for c_ats in waas.get("ats_links", []):
            k = (c_ats["provider"], c_ats["slug"].lower())
            if k not in seen_cands:
                seen_cands.add(k)
                candidates.append({**c_ats, "from_own_site": True})

        if not candidates and run_exa and op_status == "Active" and home["http_code"] == 200:
            hits, h429 = _polite_exa(f'"{name}" ({dom} OR "Y Combinator") jobs OR careers', 3, min_interval_s=max_exa_interval)
            exa_calls += 1
            if h429:
                exa_429s += 1
                errors.append({"source": "exa_mcp", "code": 429, "stage": "ats_search"})
            for c_ats in _extract_ats_from_hits(hits):
                k = (c_ats["provider"], c_ats["slug"].lower())
                if k not in seen_cands:
                    seen_cands.add(k)
                    candidates.append({**c_ats, "from_own_site": False})

        verified_ats = None
        ats_jobs: list[dict[str, Any]] = []
        rejected_ats: list[dict[str, Any]] = []
        for cand in candidates[:3]:
            board = fetch_ats_board(cand["provider"], cand["slug"])
            if not board.get("jobs"):
                continue
            ok, reason = verify_ats_ownership(
                domain=dom, company_name=name, board=board,
                discovered_from_own_site=bool(cand.get("from_own_site")),
                waas_job_titles=waas_titles, known_handles=c.get("former_names") or [],
            )
            if ok:
                verified_ats = {"provider": cand["provider"], "slug": cand["slug"], "board_url": board.get("board_url"), "reason": reason}
                ats_jobs = [enrich_job_fields(j) for j in board["jobs"]]
                break
            rejected_ats.append({"provider": cand["provider"], "slug": cand["slug"], "reason": reason})

        base_jobs = list(ats_jobs) if ats_jobs else list(waas_jobs)
        native_det_jobs: list[dict[str, Any]] = []
        rejected_careers_pages: list[dict[str, Any]] = []
        needs_hosted_llm_pages: list[str] = []

        if not verified_ats and home["http_code"] == 200:
            for pg in pages[1:]:
                if not any(k in pg["url"].lower() for k in ("career", "job", "recruit")):
                    continue
                ok_pg, pg_reason = is_valid_careers_page(pg["url"], pg.get("final_url") or pg["url"], website, pg["markdown"])
                if not ok_pg:
                    rejected_careers_pages.append({"url": pg["url"], "final_url": pg.get("final_url"), "reason": pg_reason})
                    continue
                det = extract_deterministic_native_jobs(pg, name, dom, c.get("all_locations") or "")
                if det:
                    native_det_jobs.extend(det)
                elif not base_jobs:
                    needs_hosted_llm_pages.append(pg.get("final_url") or pg["url"])

        all_jobs_raw = base_jobs + native_det_jobs
        jobs = _dedup_jobs([enrich_job_fields(j) for j in all_jobs_raw])

        f_hits: list[dict] = []
        if run_exa and op_status == "Active" and home["http_code"] == 200:
            f_hits, f429 = _polite_exa(f'"{name}" ({dom} OR "Y Combinator") funding raised seed', 3, min_interval_s=max_exa_interval)
            exa_calls += 1
            if f429:
                exa_429s += 1
                errors.append({"source": "exa_mcp", "code": 429, "stage": "funding_search"})

        combined_md = "\n".join(p["markdown"] for p in pages)
        f_det = parse_funding_evidence(name, dom, {}, f_hits, combined_md)
        f_ev = dict(f_det["evidence"]) if f_det.get("evidence") else None
        if f_ev:
            f_ev["source_tier"] = classify_funding_tier(f_ev.get("url"), f_ev.get("source_tier", 3), domain=dom)
        f_tier = f_ev.get("source_tier") if f_ev else None
        f_conf = (
            "missing" if not f_det.get("total_raised_usd")
            else ("verified_primary" if f_tier == 1 else ("verified_press" if f_tier == 2 else "aggregator_estimate"))
        )

        p_quotes = extract_pricing_cues(pages)["price_quotes"]
        pm = determine_pricing_model(dom, p_quotes, pages, "unknown", "B2B_SaaS") if home["http_code"] == 200 else "unknown"
        logo_url = verify_logo_url(dom, home["signals"]["meta"]) if home["http_code"] == 200 else None

        # Extract public social links, GitHub URL, and public contact emails deterministically from homepage
        social_links: dict[str, str] = {}
        github_url = ""
        for lk in (home["signals"].get("links") or []):
            lu = (lk.get("url") or "").strip()
            low_u = lu.lower()
            if "github.com/" in low_u and not github_url:
                m_gh = re.match(r"(https?://github\.com/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)", lu, re.I)
                if m_gh and not any(x in low_u for x in ("/login", "/signup", "/features", "/pricing")):
                    github_url = m_gh.group(1)
                    social_links.setdefault("github", github_url)
            elif ("twitter.com/" in low_u or "x.com/" in low_u) and "x" not in social_links:
                if not any(x in low_u for x in ("/intent/", "/share")):
                    social_links["x"] = lu.split("?")[0]
            elif "linkedin.com/company/" in low_u and "linkedin" not in social_links:
                social_links["linkedin"] = lu.split("?")[0]
            elif "youtube.com/" in low_u and "youtube" not in social_links:
                social_links["youtube"] = lu.split("?")[0]

        contact_emails = sorted({
            m.lower()
            for m in re.findall(r"\b(?:hello|hi|contact|info|support|jobs|careers|team|sales|founders?)@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", combined_md, re.I)
        })[:5]

        long_desc = (c.get("long_description") or "").strip()
        tags = [str(x).strip() for x in (c.get("tags") or []) if x]
        industries = [str(x).strip() for x in (c.get("industries") or []) if x]
        primary_ind = (c.get("industry") or (industries[0] if industries else "")).strip()
        sub_cats = [x for x in industries if x and x.lower() != primary_ind.lower()]
        year_founded = None
        if c.get("launched_at"):
            try:
                year_founded = datetime.fromtimestamp(int(c["launched_at"]), tz=timezone.utc).year
            except Exception:
                year_founded = None
        if not year_founded:
            m_yr = re.search(r"\b(20[0-2]\d)\b", str(batch))
            if m_yr:
                year_founded = int(m_yr.group(1))
        is_oss = bool(github_url) or any(
            k in f"{long_desc} {c.get('one_liner') or ''} {' '.join(tags)}".lower()
            for k in ("open source", "open-source")
        )

        founders = []
        for f in waas.get("founders", [])[:5]:
            fn = (f.get("full_name") or "").strip()
            if not fn:
                continue
            li_hits: list[dict] = []
            if run_exa and op_status == "Active" and home["http_code"] == 200:
                li_hits, l429 = _polite_exa(f'"{fn}" "{name}" linkedin', 2, min_interval_s=max_exa_interval)
                exa_calls += 1
                if l429:
                    exa_429s += 1
            li_det = verify_linkedin_from_search(fn, name, dom, li_hits)
            bio_text = (f.get("bio") or "").strip()
            past_cos = f.get("past_companies") or []
            edu_list = f.get("education") or []
            if bio_text and (not past_cos or not edu_list):
                p_bio, e_bio = extract_founder_bio_signals(bio_text)
                if not past_cos:
                    past_cos = p_bio
                if not edu_list:
                    edu_list = e_bio
            founders.append({
                "full_name": fn,
                "title": f.get("title") or "Co-Founder",
                "is_current": False if li_det.get("departure_signal") else True,
                "linkedin_url": li_det.get("verified_linkedin") or f.get("linkedin"),
                "linkedin_status": "verified" if li_det.get("verified_linkedin") else ("unverified_waas" if f.get("linkedin") else "missing"),
                "twitter_url": f.get("twitter"),
                "bio": bio_text,
                "avatar_url": sanitize_avatar_url(f.get("avatar_url")),
                "past_companies": past_cos,
                "education": edu_list,
                "evidence_url": f.get("evidence_url") or (f"https://www.workatastartup.com/companies/{yc_slug}" if yc_slug else None),
            })

        raw = {
            "startup": {
                "domain": dom, "name": name, "website_url": website, "yc_slug": yc_slug,
                "yc_batch": batch, "one_liner": c.get("one_liner") or "", "description": long_desc,
                "industry": primary_ind, "sub_categories": sub_cats, "smart_tags": tags,
                "team_size": c.get("team_size"), "year_founded": year_founded,
                "yc_stage": c.get("stage") or "", "regions": c.get("regions") or [],
                "is_open_source": is_oss, "github_url": github_url,
                "social_links": social_links, "contact_emails": contact_emails,
                "yc_url": c.get("url") or (f"https://www.ycombinator.com/companies/{yc_slug}" if yc_slug else ""),
                "operational_status": op_status, "former_names": c.get("former_names") or [],
                "hq_location": c.get("all_locations") or "", "pricing_model": pm,
                "verified_ats": verified_ats, "waas_jobs_count": len(waas_jobs),
                "native_det_jobs_count": len(native_det_jobs), "needs_hosted_llm_pages": needs_hosted_llm_pages,
                "total_raised_usd": f_det.get("total_raised_usd"), "funding_confidence": f_conf,
                "funding_tier": f_tier, "funding_url": f_ev.get("url") if f_ev else None,
                "logo_url": logo_url or "", "logo_verified": bool(logo_url),
                "pages_meta": [{"url": p["url"], "final_url": p.get("final_url"), "provider": p["provider_used"], "http_code": p["http_code"], "chars": len(p["markdown"])} for p in pages],
                "home_http_code": home["http_code"], "home_final_url": home.get("final_url") or website,
                "home_provider": home["provider_used"], "home_chars": len(home["markdown"]),
            },
            "jobs": jobs,
            "founders": founders,
            "rejected_ats": rejected_ats,
            "rejected_careers_pages": rejected_careers_pages,
            "raw_duplicates_deduped": max(0, len(all_jobs_raw) - len(jobs)),
        }
        return {"yc_record": c, "raw": raw, "duration_ms": round((time.time() - t0) * 1000, 2), "exa_calls": exa_calls, "exa_429s": exa_429s, "retries": retries, "failed": False, "errors": errors, "traces": traces}
    except Exception as exc:
        traces.append(traceback.format_exc()[-1500:])
        errors.append({"source": "pipeline", "error": f"{type(exc).__name__}: {exc}"})
        raw = {
            "startup": {"domain": dom, "name": name, "website_url": website, "yc_slug": yc_slug, "yc_batch": batch, "operational_status": op_status, "home_http_code": 0, "home_provider": "failed", "home_chars": 0, "pages_meta": []},
            "jobs": [], "founders": [], "rejected_ats": [], "rejected_careers_pages": [], "raw_duplicates_deduped": 0,
        }
        return {"yc_record": c, "raw": raw, "duration_ms": round((time.time() - t0) * 1000, 2), "exa_calls": exa_calls, "exa_429s": exa_429s, "retries": retries, "failed": True, "errors": errors, "traces": traces}


def run_benchmark_batch(
    name_tag: str,
    companies: list[dict[str, Any]],
    *,
    workers: int = 8,
    run_exa: bool = True,
    archive_quarantine: bool = True,
    notify_telegram: bool = False,
    push_supabase: bool = False,
    concise_telegram: bool = False,
    sb_client: SupabaseREST | None = None,
) -> dict[str, Any]:
    run_id = f"{name_tag}_{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    if push_supabase:
        db_path = EXP_DIR / "data" / "v5_staging_quarantine.sqlite"
    else:
        db_path = EXP_DIR / "data" / f"stress_{name_tag}.sqlite"
        if db_path.exists():
            db_path.unlink()
    store = V5StagingStore(db_path)
    tel = ThreadSafeTelemetry()
    proc = psutil.Process()
    cpu_t0 = proc.cpu_times()
    rss_peak_mb = proc.memory_info().rss / (1024 * 1024)

    t0 = time.time()
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(lambda c: process_one_stress(c, run_exa=run_exa), companies):
            results.append(res)
            rss_now = proc.memory_info().rss / (1024 * 1024)
            if rss_now > rss_peak_mb:
                rss_peak_mb = rss_now
            tel.record_company(
                res["duration_ms"],
                res["raw"]["startup"].get("pages_meta") or [],
                exa_calls=res["exa_calls"],
                exa_429s=res["exa_429s"],
                retries=res["retries"],
                failed=res["failed"],
                errors=res["errors"],
            )

    # Gate + Staging SQLite writes + Complete JSON Archival for every QUARANTINED / REJECTED company
    ver_counts = Counter()
    dec_counts = Counter()
    reason_counts = Counter()
    archived_ok = archived_fail = 0
    r2_uploaded = 0
    archived_items_for_tg = []
    quarantined_paths: list[str] = []
    approved_records: list[dict[str, Any]] = []
    evaluated_items: list[dict[str, Any]] = []
    llm_fallback_needed = 0
    dup_jobs_blocked = 0
    jobs_published = 0
    salaried_published = 0
    founders_count = 0
    funding_counts = Counter()
    r2_uploader = R2Uploader()
    r2_on = r2_uploader.is_configured

    t_db0 = time.time()
    for res in results:
        raw = res["raw"]
        if raw["startup"].get("needs_hosted_llm_pages"):
            llm_fallback_needed += 1
        gate = store.ingest_evaluated(raw, dataset_name=name_tag, pipeline_version=PIPELINE_VERSION)
        evaluated_items.append({"raw": raw, "gate": gate})
        dec = gate["decision"]
        ver = gate["verification_status"]
        dec_counts[dec] += 1
        ver_counts[ver] += 1
        dup_jobs_blocked += gate["duplicate_jobs_blocked"] + raw.get("raw_duplicates_deduped", 0)
        jobs_published += len(gate["approved_jobs"])
        founders_count += len(gate["approved_founders"])
        salaried_published += sum(1 for j in gate["approved_jobs"] if j.get("salary_min"))
        if gate["approved_company"]:
            funding_counts[gate["approved_company"]["funding_confidence"]] += 1
            approved_records.append({
                "run_id": run_id,
                "pipeline_version": PIPELINE_VERSION,
                "approved_company": gate["approved_company"],
                "approved_jobs": gate["approved_jobs"],
                "approved_founders": gate["approved_founders"],
                "quality_score": gate["quality_score"],
                "dimension_scores": gate["dimension_scores"],
                "verification_status": gate["verification_status"],
                "yc_record": res["yc_record"],
                "pages_meta": raw["startup"].get("pages_meta") or [],
            })
        for rc in gate["reasons"]:
            reason_counts[rc.split(":")[0]] += 1

        if dec in (QUARANTINED, REJECTED) and archive_quarantine:
            try:
                meta = archive_company_record(
                    yc_record=res["yc_record"],
                    raw_extracted=raw,
                    gate_result=gate,
                    run_id=run_id,
                    duration_ms=res["duration_ms"],
                    api_errors=res["errors"],
                    stack_traces=res["traces"],
                    pipeline_version=PIPELINE_VERSION,
                    r2_uploader=r2_uploader,
                    upload_to_r2=r2_on,
                )
                archived_ok += 1
                if meta.get("r2_status") == "r2_verified":
                    r2_uploaded += 1
                quarantined_paths.append(meta["local_path"])
                if notify_telegram and not concise_telegram:
                    payload = json.loads(Path(meta["local_path"]).read_text(encoding="utf-8"))
                    archived_items_for_tg.append({"meta": meta, "payload": payload})
            except Exception:
                archived_fail += 1

    db_write_ms = round((time.time() - t_db0) * 1000, 2)
    total_s = round(time.time() - t0, 2)
    cpu_t1 = proc.cpu_times()
    cpu_time_s = round((cpu_t1.user - cpu_t0.user) + (cpu_t1.system - cpu_t0.system), 2)
    lats = sorted(tel.latencies_ms)
    store.close()

    sb_sync_res: dict[str, Any] = {"ok": False, "status": "disabled"}
    if push_supabase:
        sb = sb_client or SupabaseREST.from_env()
        if sb is None:
            sb_sync_res = {"ok": False, "status": "missing_supabase_secrets"}
        else:
            try:
                sb_sync_res = push_system1_to_supabase(
                    sb,
                    evaluated_items,
                    run_id=run_id,
                    started_ts=t0,
                    summary={
                        "total_processed": len(companies),
                        "approved": dec_counts[APPROVED],
                        "quarantined": dec_counts[QUARANTINED],
                        "rejected": dec_counts[REJECTED],
                        "jobs_published": jobs_published,
                        "founders_count": founders_count,
                        "duplicate_jobs_blocked": dup_jobs_blocked,
                    },
                )
            except Exception as exc:
                sb_sync_res = {"ok": False, "status": f"error: {str(exc)[:180]}"}
            finally:
                if sb_client is None:
                    sb.close()

    full_zip_path: Path | None = None
    zip_r2_res: dict[str, Any] = {"ok": False, "status": "not_uploaded"}
    if archive_quarantine or concise_telegram:
        run_summary_for_zip = {
            "run_id": run_id,
            "pipeline_version": PIPELINE_VERSION,
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "duration_s": total_s,
            "companies_processed": len(companies),
            "decisions": dict(dec_counts),
            "jobs_published": jobs_published,
            "founders_count": founders_count,
            "duplicate_jobs_blocked": dup_jobs_blocked,
            "supabase": sb_sync_res,
            "top_reasons": dict(reason_counts.most_common(12)),
            "companies_index": [
                {
                    "name": (it["raw"]["startup"].get("name") or ""),
                    "domain": (it["raw"]["startup"].get("domain") or ""),
                    "yc_slug": (it["raw"]["startup"].get("yc_slug") or ""),
                    "decision": it["gate"]["decision"],
                    "quality_score": it["gate"]["quality_score"],
                    "jobs_count": len(it["gate"]["approved_jobs"]),
                    "founders": [f.get("full_name") for f in (it["raw"].get("founders") or [])],
                    "reasons": it["gate"]["reasons"],
                }
                for it in evaluated_items
            ],
        }
        full_zip_path = create_run_full_archive_zip(
            run_id=run_id,
            run_summary=run_summary_for_zip,
            approved_records=approved_records,
            quarantined_paths=quarantined_paths,
        )
        if r2_on and full_zip_path and full_zip_path.exists():
            zip_r2_res = r2_uploader.put_raw_bytes(
                f"_bundles/{full_zip_path.name}",
                full_zip_path.read_bytes(),
                content_type="application/zip",
            )

    tg_summary = None
    if notify_telegram:
        tg = TelegramReviewer()
        daily_sum = {
            "workflow": "SYSTEM 1 DAILY",
            "run_id": run_id,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
            "duration_s": total_s,
            "total_processed": len(companies),
            "approved": dec_counts[APPROVED],
            "quarantined": dec_counts[QUARANTINED],
            "rejected": dec_counts[REJECTED],
            "jobs_published": jobs_published,
            "founders_count": founders_count,
            "processing_failures": tel.processing_failures,
            "archive_successes": archived_ok,
            "archive_attempts": archived_ok + archived_fail,
            "r2_uploaded": r2_uploaded,
            "duplicate_jobs_blocked": dup_jobs_blocked,
            "median_latency_ms": _percentile(lats, 50),
            "p95_latency_ms": _percentile(lats, 95),
            "supabase": sb_sync_res,
            "top_reasons": dict(reason_counts.most_common(8)),
        }
        if concise_telegram:
            tg_summary = tg.send_concise_run_with_zip(daily_sum, full_zip_path)
        else:
            tg_summary = tg.dispatch_batch_notifications(archived_items_for_tg, daily_sum, run_id)

    report = {
        "test_name": name_tag,
        "run_id": run_id,
        "companies_count": len(companies),
        "workers": workers,
        "run_exa": run_exa,
        "total_duration_s": total_s,
        "throughput_companies_per_min": round((len(companies) / max(0.01, total_s)) * 60.0, 2),
        "avg_ms_per_company": round((total_s * 1000.0) / max(1, len(companies)), 2),
        "latency_ms": {
            "median": _percentile(lats, 50),
            "p90": _percentile(lats, 90),
            "p95": _percentile(lats, 95),
            "max": round(max(lats), 2) if lats else 0.0,
        },
        "decisions": dict(dec_counts),
        "verification_statuses": dict(ver_counts),
        "top_quarantine_or_reject_reasons": dict(reason_counts.most_common(12)),
        "jobs_published": jobs_published,
        "salaried_jobs_published": salaried_published,
        "founders_count": founders_count,
        "duplicate_jobs_blocked": dup_jobs_blocked,
        "funding_distribution_approved": dict(funding_counts),
        "supabase": sb_sync_res,
        "archive": {
            "successes": archived_ok,
            "failures": archived_fail,
            "r2_uploaded": r2_uploaded,
            "full_zip_path": str(full_zip_path) if full_zip_path else None,
            "full_zip_r2": zip_r2_res,
        },
        "telegram": tg_summary,
        "telemetry": {
            "processing_failures": tel.processing_failures,
            "retries": tel.retries,
            "api_requests_http": tel.api_requests,
            "http_status_codes": dict(tel.http_codes),
            "timeouts": tel.timeouts,
            "timeout_rate": round(tel.timeouts / max(1, tel.api_requests), 4),
            "exa_requests": tel.exa_requests,
            "exa_429_errors": tel.exa_429,
            "context_dev_requests": tel.context_requests,
            "llm_fallback_needed_count": llm_fallback_needed,
            "llm_sandbox_cost_usd": 0.0,
            "peak_rss_mb": round(rss_peak_mb, 2),
            "cpu_time_s": cpu_time_s,
            "sqlite_write_ms": db_write_ms,
        },
    }
    (STRESS_DIR / f"{name_tag}.json").write_text(json.dumps(report, indent=2))
    print(
        f"[{name_tag}] n={len(companies)} dur={total_s}s ({report['throughput_companies_per_min']}/min) "
        f"| dec={dict(dec_counts)} | jobs={jobs_published} | sb={sb_sync_res.get('ok')} "
        f"| archived={archived_ok} (r2={r2_uploaded}) | exa={tel.exa_requests} (429={tel.exa_429})"
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="v5 Progressive Stress Test & Production Daily Runner")
    parser.add_argument("--sizes", type=str, default="50,100,250,500,750,1000,1500,2000")
    parser.add_argument("--offset", type=int, default=0, help="Slice start offset in shuffled YC pool")
    parser.add_argument("--tag", type=str, default="", help="Optional custom test tag (skips overwriting stress_test_summary.json)")
    parser.add_argument("--workers", type=int, default=10)
    parser.add_argument("--exa-limit-companies", type=int, default=250, help="Run Exa search up to N companies per wave to respect keyless 429 caps")
    parser.add_argument("--cold-probe", action="store_true", help="Run uncached concurrency ablation (workers=4,8,16 on 30 companies)")
    parser.add_argument("--unseen-only", action="store_true", help="Skip companies already in Supabase startups or prior runs so every run gets brand-new companies")
    parser.add_argument("--push-supabase", action="store_true", help="Upsert APPROVED companies, jobs, founders, and run log into live Supabase")
    parser.add_argument("--concise-telegram", action="store_true", help="Send 1 concise summary message + 1 full JSON .zip instead of individual company cards")
    args = parser.parse_args()

    r = cached_http("GET", "https://yc-oss.github.io/api/companies/all.json", timeout=30)
    all_c = json.loads(r["body"])
    # Representative stratified mix across all YC batches/statuses (deterministic seed)
    random.Random(20261212).shuffle(all_c)

    sb_client: SupabaseREST | None = None
    if args.unseen_only or args.push_supabase:
        sb_client = SupabaseREST.from_env()

    if args.unseen_only:
        seen_domains: set[str] = set()
        seen_slugs: set[str] = set()
        if sb_client is not None:
            d_sb, s_sb = get_seen_keys_from_supabase(sb_client)
            seen_domains.update(d_sb)
            seen_slugs.update(s_sb)
        local_db = EXP_DIR / "data" / "v5_staging_quarantine.sqlite"
        if local_db.exists():
            st_local = V5StagingStore(local_db)
            for row in st_local.conn.execute("SELECT domain, payload_json FROM companies").fetchall():
                if row["domain"]:
                    seen_domains.add(row["domain"].lower())
                try:
                    pl = json.loads(row["payload_json"] or "{}")
                    if pl.get("yc_slug"):
                        seen_slugs.add(str(pl["yc_slug"]).lower())
                except Exception:
                    pass
            for row in st_local.conn.execute("SELECT company_domain FROM quarantined_companies").fetchall():
                if row["company_domain"]:
                    seen_domains.add(row["company_domain"].lower())
            st_local.close()

        before_len = len(all_c)
        filtered = []
        for c in all_c:
            w = (c.get("website") or "").strip()
            dom = urllib.parse.urlparse(w if "://" in w else f"https://{w}").netloc.lower().lstrip("www.") if w else ""
            if dom.startswith("www."):
                dom = dom[4:]
            slug = (c.get("slug") or "").strip().lower()
            if (dom and dom in seen_domains) or (slug and slug in seen_slugs):
                continue
            filtered.append(c)
        all_c = filtered
        print(f"[unseen-only] Skipped {before_len - len(all_c)} already-seen companies; {len(all_c)} unseen remaining.")

    sizes = [int(x.strip()) for x in args.sizes.split(",") if x.strip()]
    summary_path = STRESS_DIR / "stress_test_summary.json"
    summary_by_n = {}
    if summary_path.exists():
        for item in json.loads(summary_path.read_text()):
            summary_by_n[item["companies_count"]] = item

    if args.cold_probe:
        cold_results = []
        for w in (4, 8, 16):
            sl = all_c[4230 + w * 20 : 4230 + w * 20 + 20]
            cold_results.append(run_benchmark_batch(f"cold_w{w}_20", sl, workers=w, run_exa=True, archive_quarantine=False))
        (STRESS_DIR / "cold_concurrency_ablation.json").write_text(json.dumps(cold_results, indent=2))

    label_idx = {50: 1, 100: 2, 250: 3, 500: 4, 750: 5, 1000: 6, 1500: 7, 2000: 8}
    for n in sizes:
        idx = label_idx.get(n, n)
        tag = args.tag or f"test{idx}_{n}"
        batch = all_c[args.offset : args.offset + n]
        rep = run_benchmark_batch(
            tag,
            batch,
            workers=args.workers,
            run_exa=(n <= args.exa_limit_companies or args.exa_limit_companies > 0 and args.tag != ""),
            archive_quarantine=True,
            notify_telegram=(n == sizes[-1]),
            push_supabase=args.push_supabase,
            concise_telegram=args.concise_telegram,
            sb_client=sb_client,
        )
        if not args.tag:
            summary_by_n[n] = rep

    if sb_client is not None:
        sb_client.close()

    if not args.tag:
        ordered = [summary_by_n[k] for k in sorted(summary_by_n)]
        summary_path.write_text(json.dumps(ordered, indent=2))


if __name__ == "__main__":
    main()
