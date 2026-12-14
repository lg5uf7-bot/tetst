"""Phase Two: Independent Ground Truth Builder (Zero imports from v5 extractors/pipeline)."""
from __future__ import annotations

import concurrent.futures
import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from bs4 import BeautifulSoup

DATA_DIR = Path(__file__).resolve().parent.parent / "datasets"
UA = {"User-Agent": "Mozilla/5.0 (compatible; IndependentGTBot/1.0)"}


def _raw_get(url: str, timeout: int = 10) -> dict:
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(300_000).decode("utf-8", "ignore")
            return {"code": r.status, "final_url": r.geturl(), "body": body}
    except urllib.error.HTTPError as e:
        return {"code": e.code, "final_url": e.geturl() or url, "body": ""}
    except Exception as e:
        return {"code": 0, "final_url": url, "body": "", "error": type(e).__name__}


def _dom(u: str) -> str:
    return urllib.parse.urlparse((u or "").lower()).netloc.lstrip("www.")


def _fetch_raw_waas(slug: str) -> dict:
    r = _raw_get(f"https://www.workatastartup.com/companies/{slug}", timeout=10)
    if r["code"] != 200:
        return {"founders": [], "jobs": [], "ats_links": []}
    m = re.search(r'data-page="([^"]+)"', r["body"])
    if not m:
        return {"founders": [], "jobs": [], "ats_links": []}
    try:
        props = json.loads(html.unescape(m.group(1))).get("props") or {}
        comp = props.get("company") or {}
        founders = [
            {"full_name": f.get("full_name") or "", "title": f.get("title") or "", "linkedin": f.get("linkedin") or "", "avatar_url": f.get("avatar_url") or ""}
            for f in (comp.get("founders") or [])
        ]
        jobs = [
            {
                "title": j.get("title") or "",
                "salary_min": j.get("salary_min"),
                "salary_max": j.get("salary_max"),
                "job_url": f"https://www.workatastartup.com/jobs/{j.get('id')}" if j.get("id") else "",
            }
            for j in (comp.get("jobs") or [])
        ]
        raw_blob = json.dumps(comp)
        ats_links = []
        for prov, pat in [
            ("ashby", r"https?://jobs\.ashbyhq\.com/([a-zA-Z0-9._-]+)"),
            ("greenhouse", r"https?://(?:boards|job-boards)\.greenhouse\.io/([a-zA-Z0-9._-]+)"),
            ("lever", r"https?://jobs\.lever\.co/([a-zA-Z0-9._-]+)"),
            ("rippling", r"https?://ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([a-zA-Z0-9._-]+)"),
            ("dover", r"https?://(?:app|jobs)\.dover\.com/(?:jobs/|apply/|careers/)?([a-zA-Z0-9._-]+)"),
        ]:
            for mm in re.finditer(pat, raw_blob, re.I):
                ats_links.append((prov, mm.group(1)))
        return {"founders": founders, "jobs": jobs, "ats_links": ats_links}
    except Exception:
        return {"founders": [], "jobs": [], "ats_links": []}


def _probe_direct_ats(prov: str, slug: str) -> list[dict]:
    if prov == "ashby":
        r = _raw_get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true")
        if r["code"] == 200:
            try:
                return [{"title": j.get("title", ""), "loc": j.get("location", ""), "comp": j.get("compensationTierSummary", "")} for j in json.loads(r["body"]).get("jobs") or []]
            except Exception:
                return []
    elif prov == "greenhouse":
        r = _raw_get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
        if r["code"] == 200:
            try:
                return [{"title": j.get("title", ""), "loc": (j.get("location") or {}).get("name", ""), "comp": ""} for j in json.loads(r["body"]).get("jobs") or []]
            except Exception:
                return []
    elif prov == "lever":
        r = _raw_get(f"https://api.lever.co/v0/postings/{slug}?mode=json")
        if r["code"] == 200:
            try:
                return [{"title": j.get("text", ""), "loc": (j.get("categories") or {}).get("location", ""), "comp": ""} for j in json.loads(r["body"]) or []]
            except Exception:
                return []
    elif prov == "rippling":
        r = _raw_get(f"https://api.rippling.com/platform/api/ats/v1/board/{slug}/jobs")
        if r["code"] == 200:
            try:
                return [{"title": j.get("name", ""), "loc": "", "comp": ""} for j in json.loads(r["body"]) or []]
            except Exception:
                return []
    elif prov == "bamboohr":
        r = _raw_get(f"https://{slug}.bamboohr.com/careers/list")
        if r["code"] == 200:
            try:
                return [{"title": j.get("jobOpeningName", ""), "loc": "", "comp": ""} for j in json.loads(r["body"]).get("result") or []]
            except Exception:
                return []
    return []


def inspect_company_gt(c: dict) -> dict:
    slug = c["slug"]
    name = c["name"]
    website = (c.get("website") or "").strip()
    dom = _dom(website)
    op_status = c.get("status") or "Active"
    former_names = c.get("former_names") or []

    # 1. Raw HTTP check of website + /careers + /jobs
    home = _raw_get(website) if website.startswith("http") else {"code": 0, "final_url": "", "body": ""}
    home_dom = _dom(home.get("final_url") or "")
    name_root = re.sub(r"[^a-z0-9]", "", name.lower())
    dom_root = re.sub(r"[^a-z0-9]", "", dom.split(".")[0]) if dom else ""
    f_root = re.sub(r"[^a-z0-9]", "", home_dom.split(".")[0]) if home_dom else ""
    rebrand_ok = bool(home_dom and ((name_root and name_root in f_root) or any(re.sub(r"[^a-z0-9]", "", fn.lower()) in f_root for fn in former_names)))
    cross_redirect = bool(dom and home_dom and home_dom != dom and dom_root not in f_root and f_root not in dom_root and not rebrand_ok)

    if not website.startswith("http") or not dom:
        gt_identity_status = "invalid_missing_website"
    elif op_status == "Inactive" and (home["code"] == 0 or home["code"] >= 400):
        gt_identity_status = "stale_inactive_dead"
    elif home["code"] == 0 or home["code"] >= 400:
        gt_identity_status = "unreachable"
    elif cross_redirect:
        gt_identity_status = "redirected_external_domain"
    else:
        gt_identity_status = "verified_live"

    # Parse raw HTML links for ATS & careers URLs
    ats_candidates = []
    careers_probe = []
    home_text = ""
    if home["body"]:
        soup = BeautifulSoup(home["body"], "html.parser")
        home_text = " ".join(soup.get_text(" ").split())[:400]
        for a in soup.find_all("a", href=True):
            href = a["href"]
            txt = " ".join(a.get_text(" ").split())
            for prov, pat in [
                ("ashby", r"https?://jobs\.ashbyhq\.com/([a-zA-Z0-9._-]+)"),
                ("greenhouse", r"https?://(?:boards|job-boards)\.greenhouse\.io/([a-zA-Z0-9._-]+)"),
                ("lever", r"https?://jobs\.lever\.co/([a-zA-Z0-9._-]+)"),
                ("rippling", r"https?://ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([a-zA-Z0-9._-]+)"),
                ("dover", r"https?://(?:app|jobs)\.dover\.com/(?:jobs/|apply/|careers/)?([a-zA-Z0-9._-]+)"),
                ("bamboohr", r"https?://([a-zA-Z0-9._-]+)\.bamboohr\.com/careers"),
            ]:
                mm = re.search(pat, href, re.I)
                if mm:
                    ats_candidates.append({"provider": prov, "slug": mm.group(1), "anchor_text": txt, "href": href})

    waas = _fetch_raw_waas(slug)
    for prov, asl in waas["ats_links"]:
        ats_candidates.append({"provider": prov, "slug": asl, "anchor_text": "waas", "href": f"waas:{prov}:{asl}"})

    # Probe careers/jobs URLs directly if website alive
    if home["code"] == 200 and dom:
        for path in ("/careers", "/jobs"):
            cu = f"https://{home_dom or dom}{path}"
            cr = _raw_get(cu, timeout=8)
            c_txt = ""
            if cr["body"]:
                cs = BeautifulSoup(cr["body"], "html.parser")
                c_txt = " ".join(cs.get_text(" ").split())[:500]
                for a in cs.find_all("a", href=True):
                    for prov, pat in [
                        ("ashby", r"https?://jobs\.ashbyhq\.com/([a-zA-Z0-9._-]+)"),
                        ("greenhouse", r"https?://(?:boards|job-boards)\.greenhouse\.io/([a-zA-Z0-9._-]+)"),
                        ("lever", r"https?://jobs\.lever\.co/([a-zA-Z0-9._-]+)"),
                        ("rippling", r"https?://ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([a-zA-Z0-9._-]+)"),
                        ("dover", r"https?://(?:app|jobs)\.dover\.com/(?:jobs/|apply/|careers/)?([a-zA-Z0-9._-]+)"),
                        ("bamboohr", r"https?://([a-zA-Z0-9._-]+)\.bamboohr\.com/careers"),
                    ]:
                        mm = re.search(pat, a["href"], re.I)
                        if mm:
                            ats_candidates.append({"provider": prov, "slug": mm.group(1), "anchor_text": "careers_link", "href": a["href"]})
            careers_probe.append({"url": cu, "code": cr["code"], "final_url": cr["final_url"], "text_len": len(c_txt), "snippet": c_txt[:240]})

    # Direct ATS verification: only accept ATS boards whose slug shares token with company/domain/former_names
    verified_ats_gt = None
    seen_ac = set()
    tokens = [re.sub(r"[^a-z0-9]", "", t.lower()) for t in ([dom_root, name_root] + former_names)]
    tokens = [t for t in tokens if len(t) >= 3]
    for ac in ats_candidates:
        k = (ac["provider"], ac["slug"].lower())
        if k in seen_ac:
            continue
        seen_ac.add(k)
        s_norm = re.sub(r"[^a-z0-9]", "", ac["slug"].lower())
        if any(t in s_norm or s_norm in t for t in tokens) or ac["anchor_text"] == "waas":
            jobs_list = _probe_direct_ats(ac["provider"], ac["slug"])
            if jobs_list:
                verified_ats_gt = {"provider": ac["provider"], "slug": ac["slug"], "jobs_count": len(jobs_list), "sample_titles": [j["title"] for j in jobs_list[:8]]}
                break

    # Determine independent hiring ground truth status
    if op_status in ("Inactive", "Acquired"):
        gt_hiring = False if not verified_ats_gt else True
        gt_hiring_status = "verified_not_hiring_inactive_or_acquired" if not verified_ats_gt else "verified_ats_active"
    elif verified_ats_gt:
        gt_hiring = True
        gt_hiring_status = "verified_ats_direct"
    elif waas["jobs"]:
        gt_hiring = True
        gt_hiring_status = "verified_waas_direct"
    elif any(cp["code"] == 200 and cp["text_len"] > 200 and _dom(cp["final_url"]) == (home_dom or dom) and urllib.parse.urlparse(cp["final_url"]).path.rstrip("/") not in ("", "/login", "/candidate-login") for cp in careers_probe):
        gt_hiring = "unknown_manual_native_inspect"
        gt_hiring_status = "needs_raw_html_inspection"
    else:
        gt_hiring = False
        gt_hiring_status = "verified_no_public_board"

    return {
        "slug": slug,
        "name": name,
        "batch": c.get("batch") or "",
        "operational_status": op_status,
        "website": website,
        "domain": dom,
        "gt_identity_status": gt_identity_status,
        "home_http_code": home["code"],
        "home_final_url": home["final_url"],
        "home_text_len": len(home_text),
        "gt_hiring": gt_hiring,
        "gt_hiring_status": gt_hiring_status,
        "gt_verified_ats": verified_ats_gt,
        "gt_waas_jobs_count": len(waas["jobs"]),
        "gt_waas_sample_titles": [j["title"] for j in waas["jobs"][:6]],
        "gt_founders_waas": [{"full_name": f["full_name"], "title": f["title"], "has_s3_avatar": "X-Amz-Signature" in (f.get("avatar_url") or "")} for f in waas["founders"]],
        "careers_probe": careers_probe,
        "edge_case_tags": c.get("edge_case_tags", []),
    }


def main() -> None:
    for fname, out_name in [
        ("dataset_a_random_50.json", "ground_truth_a_50.json"),
        ("dataset_b_difficult_50.json", "ground_truth_b_50.json"),
    ]:
        ds = json.loads((DATA_DIR / fname).read_text())
        companies = ds["companies"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            gt_rows = list(ex.map(inspect_company_gt, companies))
        (DATA_DIR / out_name).write_text(json.dumps({
            "source_dataset": fname,
            "count": len(gt_rows),
            "records": gt_rows,
        }, indent=2))
        id_counts = {}
        h_counts = {}
        for r in gt_rows:
            id_counts[r["gt_identity_status"]] = id_counts.get(r["gt_identity_status"], 0) + 1
            h_counts[str(r["gt_hiring"])] = h_counts.get(str(r["gt_hiring"]), 0) + 1
        print(out_name, "identity:", id_counts, "| hiring:", h_counts)


if __name__ == "__main__":
    main()
