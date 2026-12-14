"""Phase Six & Eight: Run v5 Extraction + Quality Gate Separately on Dataset A (50 Random) & Dataset B (50 Difficult)."""
from __future__ import annotations

import concurrent.futures
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from extractors.deterministic import (
    classify_funding_tier,
    enrich_job_fields,
    extract_deterministic_native_jobs,
    extract_pricing_cues,
    is_valid_careers_page,
    parse_funding_evidence,
    sanitize_avatar_url,
    verify_linkedin_from_search,
)
from pipeline.run_v5_scale import determine_pricing_model
from quality.quality_gate import APPROVED, QUARANTINED, REJECTED
from quality.staging_store import V5StagingStore
from sources.public_apis import (
    fetch_ats_board,
    fetch_sec_form_d,
    fetch_waas_company,
    verify_ats_ownership,
    verify_logo_url,
)
from sources.search_corroborator import search_exa_mcp
from sources.web_fetcher import ATS_URL_PATTERNS, fetch_markdown_cascade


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

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "datasets"
REPORTS_DIR = ROOT_DIR / "reports"
PIPELINE_VERSION = "v5.1-pre-review"


def _dedup_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out, seen = [], set()
    for j in jobs:
        k = re.sub(r"[^a-z0-9]+", " ", (j.get("title") or "").lower()).strip()
        if k and k not in seen:
            seen.add(k)
            out.append(j)
    return out


def extract_company_v5(c: dict[str, Any]) -> dict[str, Any]:
    name = (c.get("name") or "").strip()
    website = (c.get("website") or "").strip()
    yc_slug = (c.get("slug") or "").strip()
    batch = c.get("batch") or ""
    op_status = c.get("status") or "Active"
    dom = urllib.parse.urlparse(website).netloc.lower().lstrip("www.") if website.startswith("http") else ""

    if not website.startswith("http") or not dom:
        return {
            "startup": {
                "domain": dom, "name": name, "website_url": website, "yc_slug": yc_slug,
                "yc_batch": batch, "operational_status": op_status, "former_names": c.get("former_names") or [],
                "home_http_code": 0, "home_provider": "failed", "home_chars": 0,
            },
            "jobs": [], "founders": [], "rejected_ats": [], "rejected_careers_pages": [],
        }

    home = fetch_markdown_cascade(website)
    pages = [home]
    sub_urls: list[str] = []
    for lk in home["signals"].get("links") or []:
        lu = (lk.get("url") or "").split("#")[0].rstrip("/")
        if dom in lu.lower() and any(k in lu.lower() for k in ("/career", "/job", "/recruit", "/pricing", "/plan")):
            if lu not in sub_urls and lu.rstrip("/") != website.rstrip("/"):
                sub_urls.append(lu)
    eff_dom = urllib.parse.urlparse(home.get("final_url") or website).netloc.lower().lstrip("www.") or dom
    for g in (f"https://{eff_dom}/careers", f"https://{eff_dom}/jobs", f"https://{eff_dom}/pricing"):
        if len(sub_urls) < 4 and g not in sub_urls and not any(g in u for u in sub_urls):
            sub_urls.append(g)

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        for p in ex.map(fetch_markdown_cascade, sub_urls[:3]):
            pages.append(p)

    waas = fetch_waas_company(yc_slug)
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

    if not candidates and op_status == "Active":
        hits = search_exa_mcp(f'"{name}" ({dom} OR "Y Combinator") jobs OR careers', num_results=4)
        for c_ats in _extract_ats_from_hits(hits):
            k = (c_ats["provider"], c_ats["slug"].lower())
            if k not in seen_cands:
                seen_cands.add(k)
                candidates.append({**c_ats, "from_own_site": False})

    verified_ats = None
    ats_jobs: list[dict[str, Any]] = []
    rejected_ats: list[dict[str, Any]] = []
    for cand in candidates[:4]:
        board = fetch_ats_board(cand["provider"], cand["slug"])
        if not board.get("jobs"):
            continue
        ok, reason = verify_ats_ownership(
            domain=dom,
            company_name=name,
            board=board,
            discovered_from_own_site=bool(cand.get("from_own_site")),
            waas_job_titles=waas_titles,
            known_handles=c.get("former_names") or [],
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
                needs_hosted_llm_pages.append(pg.get("final_url") or pg["url"])

    all_jobs_raw = base_jobs + native_det_jobs
    jobs = _dedup_jobs([enrich_job_fields(j) for j in all_jobs_raw])

    # Funding (SEC EDGAR + Exa + host-verified tiering)
    f_hits = search_exa_mcp(f'"{name}" ({dom} OR "Y Combinator") funding raised seed pre-seed', num_results=4)
    combined_md = "\n".join(p["markdown"] for p in pages)
    sec_data = fetch_sec_form_d(name, year_founded=2015) if op_status == "Active" else {}
    f_det = parse_funding_evidence(name, dom, sec_data, f_hits, combined_md)
    f_ev = dict(f_det["evidence"]) if f_det.get("evidence") else None
    if f_ev:
        f_ev["source_tier"] = classify_funding_tier(f_ev.get("url"), f_ev.get("source_tier", 3), domain=dom)
    f_tier = f_ev.get("source_tier") if f_ev else None
    f_conf = (
        "missing" if not f_det.get("total_raised_usd")
        else ("verified_primary" if f_tier == 1 else ("verified_press" if f_tier == 2 else "aggregator_estimate"))
    )

    p_quotes = extract_pricing_cues(pages)["price_quotes"]
    pm = determine_pricing_model(dom, p_quotes, pages, "unknown", "B2B_SaaS")
    logo_url = verify_logo_url(dom, home["signals"]["meta"]) if home["http_code"] == 200 else None

    founders = []
    for f in waas.get("founders", []):
        fn = (f.get("full_name") or "").strip()
        if not fn:
            continue
        li_hits = search_exa_mcp(f'"{fn}" "{name}" linkedin', num_results=2)
        li_det = verify_linkedin_from_search(fn, name, dom, li_hits)
        founders.append({
            "full_name": fn,
            "title": f.get("title") or "Co-Founder",
            "is_current": False if li_det.get("departure_signal") else True,
            "linkedin_url": li_det.get("verified_linkedin") or f.get("linkedin"),
            "linkedin_status": "verified" if li_det.get("verified_linkedin") else ("unverified_waas" if f.get("linkedin") else "missing"),
            "avatar_url": sanitize_avatar_url(f.get("avatar_url")),
            "had_s3_avatar": "X-Amz-Signature" in (f.get("avatar_url") or ""),
        })

    return {
        "startup": {
            "domain": dom,
            "name": name,
            "website_url": website,
            "yc_slug": yc_slug,
            "yc_batch": batch,
            "one_liner": c.get("one_liner") or "",
            "industry": c.get("industry") or "",
            "operational_status": op_status,
            "former_names": c.get("former_names") or [],
            "hq_location": c.get("all_locations") or "",
            "pricing_model": pm,
            "verified_ats": verified_ats,
            "waas_jobs_count": len(waas_jobs),
            "native_det_jobs_count": len(native_det_jobs),
            "needs_hosted_llm_pages": needs_hosted_llm_pages,
            "total_raised_usd": f_det.get("total_raised_usd"),
            "funding_confidence": f_conf,
            "funding_tier": f_tier,
            "funding_url": f_ev.get("url") if f_ev else None,
            "logo_url": logo_url or "",
            "logo_verified": bool(logo_url),
            "pages_meta": [{"url": p["url"], "final_url": p.get("final_url"), "provider": p["provider_used"], "http_code": p["http_code"], "chars": len(p["markdown"])} for p in pages],
            "home_http_code": home["http_code"],
            "home_final_url": home.get("final_url") or website,
            "home_provider": home["provider_used"],
            "home_chars": len(home["markdown"]),
        },
        "jobs": jobs,
        "founders": founders,
        "rejected_ats": rejected_ats,
        "rejected_careers_pages": rejected_careers_pages,
        "raw_duplicates_deduped": max(0, len(all_jobs_raw) - len(jobs)),
    }


def evaluate_against_gt(dataset_label: str, raw_records: list[dict], gate_results: list[dict], gt_records: list[dict]) -> dict[str, Any]:
    gt_by_slug = {g["slug"]: g for g in gt_records}

    approved = sum(1 for g in gate_results if g["decision"] == APPROVED)
    quarantined = sum(1 for g in gate_results if g["decision"] == QUARANTINED)
    rejected = sum(1 for g in gate_results if g["decision"] == REJECTED)
    scores = [g["quality_score"] for g in gate_results]

    # Hiring Precision / Recall / FP / FN on PUBLISHED (APPROVED) records vs independent GT
    tp_hiring = fp_hiring = fn_hiring = tn_hiring = 0
    fp_cases, fn_cases = [], []
    published_jobs_total = 0
    published_salaried = 0
    ats_rejected_total = 0
    s3_avatars_blocked = 0
    s3_avatars_leaked = 0
    verified_li = unverified_li = 0
    f_primary = f_press = f_agg = f_missing = 0

    for raw, gate in zip(raw_records, gate_results):
        slug = raw["startup"]["yc_slug"]
        gt = gt_by_slug[slug]
        pred_jobs = gate["approved_jobs"] if gate["decision"] == APPROVED else []
        pred_hiring = len(pred_jobs) > 0
        gt_h = gt["gt_hiring"]

        if gt_h is True:
            if pred_hiring:
                tp_hiring += 1
            else:
                fn_hiring += 1
                fn_cases.append({"slug": slug, "domain": raw["startup"]["domain"], "gt_status": gt["gt_hiring_status"], "gate_decision": gate["decision"], "reasons": gate["reasons"], "needs_llm": raw["startup"]["needs_hosted_llm_pages"]})
        elif gt_h is False:
            if pred_hiring:
                fp_hiring += 1
                fp_cases.append({"slug": slug, "domain": raw["startup"]["domain"], "pred_jobs": [j["title"] for j in pred_jobs[:5]], "gt_status": gt["gt_hiring_status"]})
            else:
                tn_hiring += 1

        published_jobs_total += len(pred_jobs)
        published_salaried += sum(1 for j in pred_jobs if j.get("salary_min"))
        ats_rejected_total += len(raw["rejected_ats"])
        for f in raw["founders"]:
            if f.get("had_s3_avatar"):
                s3_avatars_blocked += 1
            if f.get("avatar_url") and "X-Amz-Signature" in f["avatar_url"]:
                s3_avatars_leaked += 1
        for af in gate["approved_founders"]:
            if af["linkedin_status"] == "verified":
                verified_li += 1
            elif af["linkedin_status"] == "unverified":
                unverified_li += 1

        if gate["approved_company"]:
            fc = gate["approved_company"]["funding_confidence"]
            if fc == "verified_primary":
                f_primary += 1
            elif fc == "verified_press":
                f_press += 1
            elif fc == "aggregator_estimate":
                f_agg += 1
            else:
                f_missing += 1

    prec = round(tp_hiring / (tp_hiring + fp_hiring), 4) if (tp_hiring + fp_hiring) else 1.0
    rec = round(tp_hiring / (tp_hiring + fn_hiring), 4) if (tp_hiring + fn_hiring) else 1.0

    # Identity gate check: did Quarantine/Reject catch dead/missing/redirected startups?
    gt_bad_id = sum(1 for g in gt_records if g["gt_identity_status"] != "verified_live")
    caught_bad_id = sum(1 for r, g in zip(gate_results, gt_records) if g["gt_identity_status"] != "verified_live" and r["decision"] in (QUARANTINED, REJECTED))

    return {
        "dataset": dataset_label,
        "pipeline_version": PIPELINE_VERSION,
        "companies_processed": len(raw_records),
        "company_decisions": {"APPROVED": approved, "QUARANTINED": quarantined, "REJECTED": rejected},
        "approval_rate": round(approved / len(raw_records), 4),
        "quarantine_or_reject_rate": round((quarantined + rejected) / len(raw_records), 4),
        "mean_quality_score": round(sum(scores) / len(scores), 2),
        "bad_identity_caught": f"{caught_bad_id}/{gt_bad_id}",
        "hiring_ground_truth_eval": {
            "TP": tp_hiring, "FP": fp_hiring, "FN": fn_hiring, "TN": tn_hiring,
            "precision": prec, "recall": rec,
            "false_positives": fp_cases,
            "false_negatives": fn_cases,
        },
        "jobs_metrics": {
            "published_verified_jobs": published_jobs_total,
            "published_salaried_jobs": published_salaried,
            "ats_false_positives_rejected": ats_rejected_total,
            "quarantined_or_rejected_job_rows": sum(len(g["quarantined_jobs"]) for g in gate_results),
            "duplicates_blocked": sum(g["duplicate_jobs_blocked"] + r.get("raw_duplicates_deduped", 0) for g, r in zip(gate_results, raw_records)),
        },
        "founder_metrics": {
            "published_founders": sum(len(g["approved_founders"]) for g in gate_results),
            "verified_linkedins": verified_li,
            "unverified_linkedins_withheld": unverified_li,
            "s3_avatars_blocked": s3_avatars_blocked,
            "s3_avatars_leaked": s3_avatars_leaked,
        },
        "funding_metrics_approved_companies": {
            "verified_primary": f_primary,
            "verified_press": f_press,
            "aggregator_estimate": f_agg,
            "missing_cleanly_abstained": f_missing,
        },
        "review_cases_opened": sum(len(g["review_cases"]) for g in gate_results),
    }


def main() -> None:
    db_path = ROOT_DIR / "data" / "v5_staging_quarantine.sqlite"
    if db_path.exists():
        db_path.unlink()
    store = V5StagingStore(db_path)
    dashboard = {}

    for label, ds_file, gt_file, out_file in [
        ("Dataset A (50 Random YC)", "dataset_a_random_50.json", "ground_truth_a_50.json", "v5_results_a_50.json"),
        ("Dataset B (50 Difficult YC)", "dataset_b_difficult_50.json", "ground_truth_b_50.json", "v5_results_b_50.json"),
    ]:
        t0 = time.time()
        companies = json.loads((DATA_DIR / ds_file).read_text())["companies"]
        gt_records = json.loads((DATA_DIR / gt_file).read_text())["records"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
            raw_records = list(ex.map(extract_company_v5, companies))
        gate_results = [store.ingest_evaluated(r, dataset_name=label, pipeline_version=PIPELINE_VERSION) for r in raw_records]
        runtime = round(time.time() - t0, 2)

        metrics = evaluate_against_gt(label, raw_records, gate_results, gt_records)
        metrics["runtime_seconds"] = runtime
        dashboard[label] = metrics

        (DATA_DIR / out_file).write_text(json.dumps({
            "dataset": label,
            "metrics": metrics,
            "records": [{"raw": r, "gate": g} for r, g in zip(raw_records, gate_results)],
        }, indent=2))
        print(f"\n=== {label} ({runtime}s) ===")
        print(json.dumps(metrics, indent=2))

    dashboard["staging_store_counts"] = store.counts()
    store.close()
    (REPORTS_DIR / "quality_dashboard_metrics.json").write_text(json.dumps(dashboard, indent=2))
    print("\nStaging DB counts:", dashboard["staging_store_counts"])


if __name__ == "__main__":
    main()
