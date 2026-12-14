"""Hardened Parameterized Scale & Independent Validation Runner (100 & 200 Unseen Startups)."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractors.deterministic import (
    classify_funding_tier,
    enrich_job_fields,
    extract_deterministic_native_jobs,
    extract_native_careers_window,
    extract_pricing_cues,
    find_role_salary,
    is_plausible_job_title,
    is_valid_careers_page,
    parse_funding_evidence,
    sanitize_avatar_url,
)
from pipeline.run_v5_simulation import call_local_llm, dedup_jobs, determine_pricing_model
from sources.public_apis import (
    fetch_ats_board,
    fetch_waas_company,
    verify_ats_ownership,
    verify_logo_url,
)
from sources.search_corroborator import search_exa_mcp
from sources.web_fetcher import fetch_markdown_cascade

BASELINE_PATH = Path(__file__).resolve().parent.parent / "data" / "v4_baseline.json"
LLAMA_BIN = "/tmp/llama/llama-b13171/llama-server"
MODEL_PATH = "/home/user/.cache/v5-models/qwen2.5-1.5b-q3_k_m.gguf"


def _norm_domain(url: str) -> str:
    return urllib.parse.urlparse(url).netloc.lower().lstrip("www.")


def collect_one(c: dict) -> dict:
    name = c["name"]
    slug = c["slug"]
    website = c["website"].rstrip("/")
    dom = _norm_domain(website)
    batch = c.get("batch") or ""
    one_liner = c.get("one_liner") or ""

    # 1. Homepage + /careers + /pricing via pruned static_html-first fetcher
    home = fetch_markdown_cascade(website)
    pages = [home]
    cands = []
    for u in home["signals"].get("internal_high_value") or []:
        if any(k in u.lower() for k in ("career", "job", "recruit", "pricing")):
            cands.append(u)
    for suf in ("/careers", "/jobs", "/pricing"):
        if not any(suf in x.lower() for x in cands):
            cands.append(website + suf)
    seen_u = {website.lower(), (home.get("final_url") or website).rstrip("/").lower()}
    for u in cands[:4]:
        nu = u.rstrip("/").lower()
        if nu in seen_u:
            continue
        seen_u.add(nu)
        pg = fetch_markdown_cascade(u)
        if pg["http_code"] == 200 and len(pg["markdown"]) >= 150 and "404" not in pg["markdown"][:300].lower():
            pages.append(pg)

    # 2. WaaS Inertia.js + Direct ATS probing (with anti-collision gate)
    waas = fetch_waas_company(slug)
    waas_jobs = [enrich_job_fields(j) for j in (waas.get("jobs", []) if waas.get("found") else [])]

    ats_cands = []
    for p in pages:
        ats_cands.extend(p["signals"].get("ats_candidates") or [])
    if not ats_cands:
        for prov in ("ashby", "greenhouse", "lever"):
            ats_cands.append({"provider": prov, "slug": slug, "url": f"probe:{prov}:{slug}", "source": "slug_probe"})

    waas_titles = [j.get("title", "") for j in waas_jobs]
    verified_ats = None
    rejected_ats = []
    ats_jobs = []
    seen_ats = set()
    for cand in ats_cands:
        k = (cand["provider"], cand["slug"].lower())
        if k in seen_ats or cand["provider"] == "waas":
            continue
        seen_ats.add(k)
        board = fetch_ats_board(cand["provider"], cand["slug"])
        if not board.get("jobs"):
            continue
        ok, reason = verify_ats_ownership(
            dom,
            name,
            board,
            discovered_from_own_site=(cand["source"] in ("website_link", "raw_html_embed", "context_dev")),
            waas_job_titles=waas_titles,
        )
        if ok:
            verified_ats = {"provider": cand["provider"], "slug": cand["slug"], "board_url": board.get("board_url"), "reason": reason}
            ats_jobs = [enrich_job_fields(j) for j in board["jobs"]]
            break
        else:
            rejected_ats.append({"provider": cand["provider"], "slug": cand["slug"], "reason": reason})

    # 3. Deterministic native careers extraction when no verified ATS (even if WaaS exists, to catch extra roles)
    base_jobs = list(ats_jobs) if ats_jobs else list(waas_jobs)
    native_det_jobs = []
    rejected_careers_pages = []
    llm_candidate_pages = []

    if not verified_ats:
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
                llm_candidate_pages.append({
                    "url": pg["url"],
                    "final_url": pg.get("final_url") or pg["url"],
                    "markdown": pg["markdown"],
                    "chars": len(pg["markdown"]),
                })

    jobs = dedup_jobs([enrich_job_fields(j) for j in (base_jobs + native_det_jobs)])

    # 4. Exa MCP Funding Search (1 fast call) + honest Tier 1/2/3/4 labeling
    f_hits = search_exa_mcp(f'"{name}" ({dom} OR "Y Combinator") funding raised seed pre-seed', num_results=4)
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

    # 5. Pricing, Logo, Avatars
    p_quotes = extract_pricing_cues(pages)["price_quotes"]
    pm = determine_pricing_model(dom, p_quotes, pages, "unknown", "B2B_SaaS")
    logo_url = verify_logo_url(dom, home["signals"]["meta"])
    avatars_ok = 0
    avatars_rejected = 0
    for f in waas.get("founders", []):
        av = f.get("avatar_url")
        if av:
            if sanitize_avatar_url(av):
                avatars_ok += 1
            else:
                avatars_rejected += 1

    return {
        "domain": dom,
        "name": name,
        "website": website,
        "batch": batch,
        "yc_is_hiring": bool(c.get("isHiring")),
        "pages_meta": [{"url": p["url"], "final_url": p.get("final_url"), "provider": p["provider_used"], "http_code": p["http_code"], "chars": len(p["markdown"])} for p in pages],
        "llm_candidate_pages": llm_candidate_pages,
        "rejected_careers_pages": rejected_careers_pages,
        "verified_ats": verified_ats,
        "rejected_ats": rejected_ats,
        "jobs": jobs,
        "waas_jobs_count": len(waas_jobs),
        "native_det_jobs_count": len(native_det_jobs),
        "funding_usd": f_det.get("total_raised_usd"),
        "funding_confidence": f_conf,
        "funding_tier": f_tier,
        "funding_url": f_ev.get("url") if f_ev else None,
        "pricing_model": pm,
        "logo_verified": bool(logo_url),
        "logo_url": logo_url,
        "founders_waas_count": len(waas.get("founders", [])),
        "avatars_ok": avatars_ok,
        "avatars_rejected_s3": avatars_rejected,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=100)
    ap.add_argument("--offset", type=int, default=0)
    ap.add_argument("--port", type=int, default=18098)
    ap.add_argument("--out", type=str, required=True)
    args = ap.parse_args()

    t0 = time.time()
    base_doms = {s["domain"] for s in json.loads(BASELINE_PATH.read_text())["startups"]}
    all_yc = json.loads(urllib.request.urlopen("https://yc-oss.github.io/api/companies/all.json", timeout=20).read().decode())
    recent = [
        c for c in all_yc
        if c.get("batch") in ("Winter 2026", "Summer 2026", "Spring 2026", "Fall 2025", "Summer 2025")
        and c.get("website")
        and c.get("status") == "Active"
        and _norm_domain(c["website"]) not in base_doms
    ]
    sample = recent[args.offset:args.offset + args.count]
    print(f"Running {len(sample)} unseen YC startups (offset={args.offset}, hiring flag={sum(1 for c in sample if c.get('isHiring'))}/{len(sample)})...")

    t_col = time.time()
    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for i, res in enumerate(ex.map(collect_one, sample), 1):
            rows.append(res)
            if i % 25 == 0 or i == len(sample):
                print(f"  Collected {i}/{len(sample)} in {time.time() - t_col:.1f}s...", flush=True)
    col_s = round(time.time() - t_col, 2)

    need_llm = [r for r in rows if r["llm_candidate_pages"]]
    print(f"Collection done in {col_s}s. Validated native careers pages needing LLM fallback: {len(need_llm)}/{len(sample)}")

    t_llm = time.time()
    llm_jobs_added = 0
    if need_llm:
        proc = subprocess.Popen(
            [LLAMA_BIN, "-m", MODEL_PATH, "--host", "127.0.0.1", "--port", str(args.port), "-c", "1536", "-t", "2"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(40):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{args.port}/health", timeout=2)
                    break
                except Exception:
                    time.sleep(0.3)
            for r in need_llm:
                cp = r["llm_candidate_pages"][0]
                win = extract_native_careers_window(cp["markdown"], max_chars=2600)
                j_res = call_local_llm(
                    args.port,
                    f"Extract ALL specific open job titles hiring at {r['name']} ({r['domain']}) from this page. "
                    f"Exclude generic headings like 'Careers' or 'Open Positions'. "
                    f"Return JSON: {{\"jobs\": [{{\"title\": str}}]}}. Return {{\"jobs\": []}} if none.\n\nPAGE:\n{win}",
                    max_tokens=260,
                )
                if j_res and isinstance(j_res.get("jobs"), list):
                    for nj in j_res["jobs"]:
                        if isinstance(nj, dict) and nj.get("title"):
                            t = str(nj["title"]).strip()
                            if not is_plausible_job_title(t, r["name"]):
                                continue
                            sal = find_role_salary(t, cp["markdown"])
                            r["jobs"].append(enrich_job_fields({
                                "global_id": f"native:{r['domain']}:{re.sub(r'[^a-z0-9]+', '-', t.lower()).strip('-')}",
                                "ats_type": "native_website",
                                "ats_slug": r["domain"],
                                "title": t,
                                "job_url": cp["final_url"],
                                "salary_min": sal["salary_min"],
                                "salary_max": sal["salary_max"],
                                "salary_currency": sal["salary_currency"],
                                "salary_quote": sal["quote"],
                            }))
                            llm_jobs_added += 1
                    r["jobs"] = dedup_jobs([enrich_job_fields(j) for j in r["jobs"]])
        finally:
            proc.terminate()
            proc.wait(timeout=10)
    llm_s = round(time.time() - t_llm, 2)

    prov_counts = {}
    failed_homepages = 0
    for r in rows:
        for p in r["pages_meta"]:
            prov_counts[p["provider"]] = prov_counts.get(p["provider"], 0) + 1
        if r["pages_meta"] and r["pages_meta"][0]["http_code"] not in (200, 301, 302) and r["pages_meta"][0]["provider"] == "failed":
            failed_homepages += 1
        del r["llm_candidate_pages"]

    total_jobs = sum(len(r["jobs"]) for r in rows)
    jobs_with_sal = sum(1 for r in rows for j in r["jobs"] if j.get("salary_min"))
    hiring_found = sum(1 for r in rows if r["jobs"])
    funding_found = sum(1 for r in rows if r["funding_usd"])
    funding_primary = sum(1 for r in rows if r["funding_confidence"] == "verified_primary")
    funding_press = sum(1 for r in rows if r["funding_confidence"] == "verified_press")
    funding_agg = sum(1 for r in rows if r["funding_confidence"] == "aggregator_estimate")
    ats_fp_rej = sum(len(r["rejected_ats"]) for r in rows)
    careers_redir_rej = sum(len(r["rejected_careers_pages"]) for r in rows)
    logos_ok = sum(1 for r in rows if r["logo_verified"])
    s3_rej = sum(r["avatars_rejected_s3"] for r in rows)

    # Strip heavy job descriptions before saving JSON
    for r in rows:
        for j in r["jobs"]:
            j.pop("description", None)

    summary = {
        "startups_tested": len(rows),
        "offset": args.offset,
        "total_runtime_s": round(time.time() - t0, 2),
        "collection_s": col_s,
        "llm_s": llm_s,
        "native_llm_calls": len(need_llm),
        "page_providers": prov_counts,
        "failed_homepages": failed_homepages,
        "careers_pages_rejected": careers_redir_rej,
        "startups_with_jobs": hiring_found,
        "total_jobs": total_jobs,
        "native_det_jobs": sum(r["native_det_jobs_count"] for r in rows),
        "llm_native_jobs_added": llm_jobs_added,
        "jobs_with_salary": jobs_with_sal,
        "ats_false_positives_rejected": ats_fp_rej,
        "startups_with_funding": funding_found,
        "funding_verified_primary": funding_primary,
        "funding_verified_press": funding_press,
        "funding_aggregator_estimate": funding_agg,
        "pricing_classified": sum(1 for r in rows if r["pricing_model"] != "unknown"),
        "logos_verified": logos_ok,
        "expiring_s3_avatars_blocked": s3_rej,
    }
    Path(args.out).write_text(json.dumps({"summary": summary, "startups": rows}, indent=2))
    print("\n=== SCALE REPORT ===", args.out)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
