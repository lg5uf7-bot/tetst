"""Stage 1: Collect & cache live real-world evidence across all 20 v4 audit startups."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sources.web_fetcher import crawl_startup_pages, fetch_markdown_cascade
from sources.public_apis import (
    fetch_yc_data,
    fetch_waas_company,
    fetch_ats_board,
    verify_ats_ownership,
    fetch_sec_form_d,
    fetch_github_org,
    fetch_hn_mentions,
    verify_logo_url,
)
from sources.search_corroborator import corroborate_startup_search
from extractors.deterministic import (
    parse_salary,
    normalize_role_family,
    normalize_seniority,
    parse_funding_evidence,
    sanitize_avatar_url,
    verify_linkedin_from_search,
    extract_pricing_cues,
)

BASELINE_PATH = Path(__file__).resolve().parent.parent / "data" / "v4_baseline.json"
OUT_PATH = Path(__file__).resolve().parent.parent / "data" / "collected_evidence_20.json"


def run():
    base = json.loads(BASELINE_PATH.read_text())
    founders_by_dom = {}
    for f in base["founders"]:
        founders_by_dom.setdefault(f["startup_domain"], []).append(f)

    fp_by_dom = {}
    for fp in base["ats_review_queue_false_positives"]:
        fp_by_dom.setdefault(fp["startup_domain"], []).append(fp)

    records = []
    t_start = time.time()

    for idx, st in enumerate(base["startups"], 1):
        dom = st["domain"]
        name = st["name"]
        yc_slug = st["yc_slug"]
        website = st["website_url"]
        if website.startswith("http://"):
            website_https = "https://" + website[7:]
        else:
            website_https = website

        print(f"[{idx:02d}/20] Collecting {name} ({dom}) ...", flush=True)

        # 1. YC & WaaS
        yc_data = fetch_yc_data(yc_slug, name, dom)
        waas_data = fetch_waas_company(yc_slug)

        # 2. Adaptive Website Crawl (homepage + /careers + /pricing + /about)
        extra_urls = []
        if st.get("careers_url") and dom in (st.get("careers_url") or ""):
            extra_urls.append(st["careers_url"])
        crawl = crawl_startup_pages(website_https, extra_urls=extra_urls, max_subpages=4)

        # 3. Search Corroboration (Exa + Context.dev)
        f_names = [f["full_name"] for f in founders_by_dom.get(dom, [])]
        search_res = corroborate_startup_search(name, dom, st.get("yc_batch"), f_names)

        # 4. SEC EDGAR, GitHub, HN
        sec_data = fetch_sec_form_d(name, year_founded=st.get("year_founded"), founder_names=f_names)
        # Prefer discovered GitHub from website if missing in baseline
        gh_url = st.get("github_url")
        for p in crawl["pages"]:
            gh_url = gh_url or p["signals"]["social_links"].get("github")
        gh_data = fetch_github_org(gh_url)
        hn_hits = fetch_hn_mentions(name, dom)

        # 5. ATS Discovery + Deterministic Anti-Collision Gate
        ats_candidates = []
        seen_ats = set()
        # From website crawl
        for p in crawl["pages"]:
            for c in p["signals"]["ats_candidates"]:
                k = (c["provider"], c["slug"].lower())
                if k not in seen_ats:
                    seen_ats.add(k)
                    ats_candidates.append({**c, "from_own_site": True})
        # From search
        for c in search_res["discovered_ats"]:
            k = (c["provider"], c["slug"].lower())
            if k not in seen_ats:
                seen_ats.add(k)
                ats_candidates.append({**c, "from_own_site": False})
        # Also include baseline v4 ATS to verify our gate!
        if st.get("ats_provider") and st.get("ats_board_slug"):
            k = (st["ats_provider"], st["ats_board_slug"].lower())
            if k not in seen_ats:
                seen_ats.add(k)
                ats_candidates.append({"provider": st["ats_provider"], "slug": st["ats_board_slug"], "url": st.get("careers_url"), "from_own_site": True, "source": "v4_baseline"})

        verified_ats = None
        rejected_ats = []
        all_jobs = []
        waas_titles = [j.get("title", "") for j in waas_data["jobs"]]
        known_handles = [
            v.rstrip("/").split("/")[-1]
            for v in (st.get("social_links") or {}).values()
            if isinstance(v, str) and "/" in v
        ]

        for cand in ats_candidates:
            prov = cand["provider"]
            if prov == "waas":
                continue  # handled by waas_data
            board = fetch_ats_board(prov, cand["slug"])
            if board["jobs"]:
                ok, reason = verify_ats_ownership(
                    dom,
                    name,
                    board,
                    discovered_from_own_site=cand["from_own_site"],
                    waas_job_titles=waas_titles,
                    known_handles=known_handles,
                )
                if ok and verified_ats is None:
                    verified_ats = {
                        "provider": prov,
                        "slug": cand["slug"],
                        "board_url": board["board_url"],
                        "reason": reason,
                        "jobs_count": len(board["jobs"]),
                    }
                    for j in board["jobs"]:
                        sal = parse_salary(f"{j.get('comp_summary','')} {j.get('compensation','')} {j.get('description','')}")
                        all_jobs.append({
                            **j,
                            "role_family": normalize_role_family(j["title"]),
                            "seniority": normalize_seniority(j["title"]),
                            "salary_min": sal["salary_min"],
                            "salary_max": sal["salary_max"],
                            "salary_currency": sal["salary_currency"],
                            "salary_quote": sal["quote"],
                        })
                else:
                    rejected_ats.append({"provider": prov, "slug": cand["slug"], "reason": reason, "sample_titles": [x["title"] for x in board["jobs"][:3]]})

        # Add WaaS jobs if no external ATS board already gave the exact same jobs (or merge if ATS absent)
        if waas_data["jobs"] and not all_jobs:
            for j in waas_data["jobs"]:
                sal = parse_salary(j.get("description") or "")
                smin = j.get("salary_min") or sal["salary_min"]
                smax = j.get("salary_max") or sal["salary_max"]
                scur = "USD" if (smin and not sal["salary_currency"]) else sal["salary_currency"]
                all_jobs.append({
                    **j,
                    "role_family": normalize_role_family(j["title"]),
                    "seniority": normalize_seniority(j["title"]),
                    "salary_min": smin,
                    "salary_max": smax,
                    "salary_currency": scur,
                    "salary_quote": sal["quote"] or (f"WaaS JSON: {smin}-{smax}" if smin else None),
                })

        # 6. Deterministic Funding, Pricing, Founders, Socials, Logo
        press_snippets = []
        for fh in search_res["funding_hits"][:3]:
            fu = (fh.get("url") or "").lower()
            if any(d in fu for d in (dom.lower(), "techfundingnews", "finsmes", "convective.substack", "newsfilecorp", "gobignews", "wsgr", "businessinsider", "techcrunch")) and not any(fu.rstrip("/") == p["url"].rstrip("/").lower() for p in crawl["pages"]):
                pr = fetch_markdown_cascade(fh["url"])
                if pr["http_code"] == 200 and pr["markdown"]:
                    press_snippets.append({"url": fh["url"], "title": fh.get("title", ""), "snippet": pr["markdown"][:2500]})

        combined_md = "\n\n".join(f"--- PAGE: {p['url']} ({p['provider_used']}) ---\n{p['markdown']}" for p in crawl["pages"])
        funding_det = parse_funding_evidence(name, dom, sec_data, search_res["funding_hits"] + press_snippets, combined_md)
        pricing_det = extract_pricing_cues(crawl["pages"])

        # Collect verified social links from website + YC
        site_socials = {}
        emails = set()
        home_meta = crawl["pages"][0]["signals"]["meta"] if crawl["pages"] else {}
        for p in crawl["pages"]:
            for k, v in p["signals"]["social_links"].items():
                site_socials.setdefault(k, v)
            emails.update(p["signals"]["emails"])
        logo_url = verify_logo_url(dom, home_meta)

        # Founder verification
        verified_founders = []
        for f in founders_by_dom.get(dom, []):
            fn = f["full_name"]
            f_search = search_res["founder_evidence"].get(fn, [])
            v_li = verify_linkedin_from_search(fn, name, dom, f_search)
            verified_founders.append({
                "full_name": fn,
                "baseline_title": f["title"],
                "baseline_linkedin": f["linkedin"],
                "verified_linkedin": v_li["verified_linkedin"],
                "linkedin_evidence": v_li["linkedin_evidence"],
                "departure_signal": v_li["departure_signal"],
                "avatar_url": sanitize_avatar_url(f["avatar_url"]),
                "search_snippets": [{"title": h["title"], "url": h["url"], "snippet": h["snippet"][:350]} for h in f_search[:3]],
            })

        rec = {
            "domain": dom,
            "name": name,
            "website_url": website_https,
            "yc_slug": yc_slug,
            "yc_batch": st.get("yc_batch"),
            "yc_oss": yc_data["yc_oss"],
            "yc_official": yc_data["yc_official"],
            "waas_found": waas_data["found"],
            "waas_jobs_count": len(waas_data["jobs"]),
            "waas_founders": waas_data["founders"],
            "pages": [
                {"url": p["url"], "http_code": p["http_code"], "provider": p["provider_used"], "chars": len(p["markdown"]), "markdown": p["markdown"][:6000]}
                for p in crawl["pages"]
            ],
            "verified_ats": verified_ats,
            "rejected_ats": rejected_ats,
            "ats_jobs": all_jobs,
            "funding_det": funding_det,
            "sec_form_d": sec_data,
            "github": gh_data,
            "hn_mentions": hn_hits,
            "pricing_det": pricing_det,
            "site_socials": site_socials,
            "emails": sorted(emails),
            "logo_url": logo_url,
            "funding_search_hits": [{"title": h["title"], "url": h["url"], "snippet": h["snippet"][:400]} for h in search_res["funding_hits"][:4]],
            "press_pages": press_snippets,
            "careers_search_hits": [{"title": h["title"], "url": h["url"], "snippet": h["snippet"][:350]} for h in search_res["careers_hits"][:4]],
            "founders": verified_founders,
        }
        records.append(rec)
        print(
            f"    ATS={verified_ats['provider']+':'+verified_ats['slug'] if verified_ats else ('waas' if waas_data['jobs'] else 'native/none')} "
            f"jobs={len(all_jobs)} funding_det={funding_det['total_raised_usd']} pages={len(crawl['pages'])} logo={'Y' if logo_url else 'N'}",
            flush=True,
        )

    OUT_PATH.write_text(json.dumps({"collected_at_s": round(time.time() - t_start, 2), "startups": records}, indent=2))
    print(f"\nDone in {time.time() - t_start:.1f}s -> {OUT_PATH}")


if __name__ == "__main__":
    run()
