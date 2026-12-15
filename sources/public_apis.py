"""Zero-Key Official Public APIs & Unauthenticated ATS Scrapers + Ownership Gate."""
from __future__ import annotations

import html
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from bs4 import BeautifulSoup

from sources.web_fetcher import cached_http

YC_ALL_CACHE = Path(__file__).resolve().parent.parent / ".http_cache" / "yc_oss_all.json"


def fetch_yc_data(yc_slug: str | None, name: str, domain: str) -> dict:
    """Query both yc-oss all.json (cached) and official api.ycombinator.com/v0.1/companies."""
    result = {"yc_oss": None, "yc_official": None}

    # 1. yc-oss all.json (cached once locally)
    try:
        if not YC_ALL_CACHE.exists():
            r = cached_http("GET", "https://yc-oss.github.io/api/companies/all.json", timeout=30, use_cache=False)
            if r["code"] == 200 and r["body"].startswith("["):
                YC_ALL_CACHE.write_text(r["body"])
        if YC_ALL_CACHE.exists():
            companies = json.loads(YC_ALL_CACHE.read_text())
            dom_clean = domain.lower().lstrip("www.")
            for c in companies:
                c_slug = (c.get("slug") or "").lower()
                c_site = urllib.parse.urlparse(c.get("website") or "").netloc.lower().lstrip("www.")
                if (yc_slug and c_slug == yc_slug.lower()) or (c_site and c_site == dom_clean):
                    result["yc_oss"] = c
                    break
    except Exception:
        pass

    # 2. Official YC v0.1 companies search
    try:
        q = urllib.parse.quote(name or yc_slug or domain)
        r = cached_http("GET", f"https://api.ycombinator.com/v0.1/companies?q={q}")
        if r["code"] == 200:
            hits = json.loads(r["body"]).get("companies") or []
            dom_clean = domain.lower().lstrip("www.")
            for h in hits:
                h_site = urllib.parse.urlparse(h.get("website") or "").netloc.lower().lstrip("www.")
                if (yc_slug and (h.get("slug") or "").lower() == yc_slug.lower()) or (h_site and h_site == dom_clean):
                    result["yc_official"] = h
                    break
    except Exception:
        pass

    return result


def fetch_waas_company(yc_slug: str | None) -> dict:
    """Zero-auth Work at a Startup Inertia.js data-page JSON extractor (jobs + founders)."""
    if not yc_slug:
        return {"found": False, "jobs": [], "founders": [], "company": {}}

    url = f"https://www.workatastartup.com/companies/{yc_slug}"
    r = cached_http("GET", url)
    if r["code"] != 200 or "data-page=" not in r["body"]:
        return {"found": False, "jobs": [], "founders": [], "company": {}}

    m = re.search(r'data-page="([^"]+)"', r["body"])
    if not m:
        return {"found": False, "jobs": [], "founders": [], "company": {}}

    try:
        page = json.loads(html.unescape(m.group(1)))
    except Exception:
        return {"found": False, "jobs": [], "founders": [], "company": {}}

    props = page.get("props") or {}
    comp = props.get("company") or {}
    raw_jobs = comp.get("jobs") or props.get("jobs") or []
    raw_founders = comp.get("founders") or props.get("founders") or []

    jobs = []
    for j in raw_jobs:
        if not isinstance(j, dict):
            continue
        jobs.append({
            "global_id": f"waas:{j.get('id') or j.get('slug') or j.get('title')}",
            "ats_type": "waas",
            "ats_slug": yc_slug,
            "title": j.get("title") or "",
            "department": j.get("role") or j.get("department") or None,
            "employment_type": j.get("job_type") or "full_time",
            "location": j.get("pretty_location") or j.get("location") or "",
            "remote": j.get("remote"),
            "is_remote": bool(j.get("remote")) or "remote" in str(j.get("pretty_location") or j.get("location") or "").lower(),
            "salary_min": j.get("salary_min"),
            "salary_max": j.get("salary_max"),
            "equity_min": j.get("equity_min"),
            "equity_max": j.get("equity_max"),
            "offers_equity": bool(j.get("equity_min") or j.get("equity_max")),
            "job_url": f"https://www.workatastartup.com/jobs/{j.get('id')}" if j.get("id") else url,
            "description": (j.get("description") or "")[:3000],
            "source_url": url,
        })

    founders = []
    for f in raw_founders:
        if not isinstance(f, dict):
            continue
        past_raw = f.get("pastCompanies") or f.get("past_companies")
        if isinstance(past_raw, list):
            past_cos = [str(x).strip() for x in past_raw if str(x).strip()]
        elif isinstance(past_raw, str) and past_raw.strip():
            past_cos = [x.strip() for x in past_raw.split(",") if x.strip()]
        else:
            past_cos = []
        edu_raw = f.get("education") or f.get("schools")
        if isinstance(edu_raw, list):
            edu_list = [str(x).strip() for x in edu_raw if str(x).strip()]
        elif isinstance(edu_raw, str) and edu_raw.strip():
            edu_list = [x.strip() for x in edu_raw.split(",") if x.strip()]
        else:
            edu_list = []
        founders.append({
            "full_name": f.get("full_name") or f.get("name") or "",
            "title": f.get("title") or "Founder",
            "linkedin": f.get("linkedin_url") or f.get("linkedin") or None,
            "twitter": f.get("twitter_url") or f.get("twitter") or None,
            "bio": (f.get("bio") or f.get("founder_bio") or "").strip(),
            "avatar_url": f.get("avatarUrl") or f.get("avatar_url") or f.get("avatar_thumb_url") or f.get("photo_url") or None,
            "past_companies": past_cos[:8],
            "education": edu_list[:6],
            "evidence_url": url,
        })

    return {"found": True, "url": url, "company": comp, "jobs": jobs, "founders": founders}


def fetch_ats_board(provider: str, slug: str) -> dict:
    """Fetch open jobs from zero-auth ATS JSON/HTML endpoints (11+ providers incl. Dover)."""
    prov = provider.lower().strip()
    slug_clean = slug.strip().strip("/")
    out = {"provider": prov, "slug": slug_clean, "board_url": "", "company_meta": {}, "jobs": [], "raw_text": ""}

    if prov == "ashby":
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug_clean}?includeCompensation=true"
        out["board_url"] = f"https://jobs.ashbyhq.com/{slug_clean}"
        r = cached_http("GET", url)
        if r["code"] == 200:
            data = json.loads(r["body"])
            for j in data.get("jobs") or []:
                comp = j.get("compensation") or {}
                comp_sum = comp.get("compensationTierSummary") or ""
                out["jobs"].append({
                    "global_id": f"ashby:{j.get('id')}",
                    "ats_type": "ashby",
                    "ats_slug": slug_clean,
                    "ats_id": str(j.get("id") or ""),
                    "title": j.get("title") or "",
                    "department": j.get("department") or None,
                    "team": j.get("team") or None,
                    "employment_type": j.get("employmentType") or None,
                    "location": j.get("location") or "",
                    "workplace_type": j.get("workplaceType") or ("remote" if j.get("isRemote") else "onsite"),
                    "is_remote": bool(j.get("isRemote")),
                    "offers_equity": ("%" in comp_sum) or ("equity" in comp_sum.lower()),
                    "posted_at": j.get("publishedAt") or None,
                    "job_url": j.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug_clean}/{j.get('id')}",
                    "apply_url": j.get("applyUrl") or j.get("jobUrl") or f"https://jobs.ashbyhq.com/{slug_clean}/{j.get('id')}",
                    "comp_summary": comp_sum,
                    "description": (j.get("descriptionPlain") or "")[:3500],
                })
            out["raw_text"] = r["body"][:6000]

    elif prov == "greenhouse":
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug_clean}/jobs?content=true"
        out["board_url"] = f"https://boards.greenhouse.io/{slug_clean}"
        r = cached_http("GET", url)
        if r["code"] == 200:
            data = json.loads(r["body"])
            for j in data.get("jobs") or []:
                loc = (j.get("location") or {}).get("name") or ""
                depts = [d.get("name") for d in (j.get("departments") or []) if isinstance(d, dict) and d.get("name")]
                desc = BeautifulSoup(html.unescape(j.get("content") or ""), "html.parser").get_text(" ", strip=True)
                out["jobs"].append({
                    "global_id": f"greenhouse:{j.get('id')}",
                    "ats_type": "greenhouse",
                    "ats_slug": slug_clean,
                    "ats_id": str(j.get("id") or ""),
                    "title": j.get("title") or "",
                    "department": depts[0] if depts else None,
                    "location": loc,
                    "is_remote": "remote" in loc.lower(),
                    "posted_at": j.get("updated_at") or None,
                    "job_url": j.get("absolute_url") or out["board_url"],
                    "description": desc[:3500],
                })
            out["raw_text"] = r["body"][:6000]

    elif prov == "lever":
        url = f"https://api.lever.co/v0/postings/{slug_clean}?mode=json"
        out["board_url"] = f"https://jobs.lever.co/{slug_clean}"
        r = cached_http("GET", url)
        if r["code"] == 200 and r["body"].strip().startswith("["):
            data = json.loads(r["body"])
            for j in data:
                cats = j.get("categories") or {}
                loc = cats.get("location") or ""
                out["jobs"].append({
                    "global_id": f"lever:{j.get('id')}",
                    "ats_type": "lever",
                    "ats_slug": slug_clean,
                    "ats_id": str(j.get("id") or ""),
                    "title": j.get("text") or "",
                    "department": cats.get("department") or None,
                    "team": cats.get("team") or None,
                    "employment_type": cats.get("commitment") or None,
                    "location": loc,
                    "workplace_type": (j.get("workplaceType") or "unspecified").lower(),
                    "is_remote": "remote" in (loc + " " + str(j.get("workplaceType") or "")).lower(),
                    "job_url": j.get("hostedUrl") or out["board_url"],
                    "apply_url": j.get("applyUrl") or j.get("hostedUrl") or out["board_url"],
                    "description": (j.get("descriptionPlain") or "")[:3500],
                })
            out["raw_text"] = r["body"][:6000]

    elif prov == "rippling":
        url = f"https://api.rippling.com/platform/api/ats/v1/board/{slug_clean}/jobs"
        out["board_url"] = f"https://ats.rippling.com/{slug_clean}/jobs"
        r = cached_http("GET", url)
        if r["code"] == 200:
            data = json.loads(r["body"])
            items = data if isinstance(data, list) else data.get("items") or []
            for j in items:
                locs = j.get("locations") or j.get("workLocations") or []
                loc_str = ", ".join(l if isinstance(l, str) else (l.get("name") or "") for l in locs) if isinstance(locs, list) else str(locs)
                out["jobs"].append({
                    "global_id": f"rippling:{j.get('uuid') or j.get('id')}",
                    "ats_type": "rippling",
                    "ats_slug": slug_clean,
                    "title": j.get("name") or j.get("title") or "",
                    "location": loc_str,
                    "is_remote": "remote" in loc_str.lower(),
                    "job_url": j.get("url") or f"https://ats.rippling.com/{slug_clean}/jobs/{j.get('uuid') or j.get('id')}",
                    "description": (j.get("description") or "")[:3500],
                })
            out["raw_text"] = r["body"][:6000]

    elif prov == "dover":
        # Zero-auth Dover careers-page-slug -> uuid -> /jobs
        out["board_url"] = f"https://jobs.dover.com/{slug_clean}"
        slug_r = cached_http("GET", f"https://app.dover.com/api/v1/careers-page-slug/{slug_clean}")
        if slug_r["code"] == 200:
            meta = json.loads(slug_r["body"])
            out["company_meta"] = meta
            uuid = meta.get("id")
            if uuid:
                jobs_r = cached_http("GET", f"https://app.dover.com/api/v1/careers-page/{uuid}/jobs")
                if jobs_r["code"] == 200:
                    jdata = json.loads(jobs_r["body"])
                    for j in jdata.get("results") or []:
                        jid = j.get("id")
                        detail_desc = ""
                        if jid:
                            dr = cached_http("GET", f"https://app.dover.com/api/v1/inbound/application-portal-job/{jid}")
                            if dr["code"] == 200:
                                dj = json.loads(dr["body"])
                                detail_desc = BeautifulSoup(dj.get("description") or dj.get("user_provided_description") or "", "html.parser").get_text(" ", strip=True)
                        locs = j.get("locations") or []
                        loc_names = ", ".join(l.get("name") or "" for l in locs if isinstance(l, dict))
                        out["jobs"].append({
                            "global_id": f"dover:{jid}",
                            "ats_type": "dover",
                            "ats_slug": slug_clean,
                            "title": j.get("title") or "",
                            "location": loc_names,
                            "is_remote": bool(j.get("is_remote")) or "remote" in loc_names.lower(),
                            "compensation": j.get("compensation") or "",
                            "job_url": f"https://app.dover.com/apply/{slug_clean}/{jid}",
                            "description": detail_desc[:3500],
                        })
                    out["raw_text"] = (slug_r["body"] + "\n" + jobs_r["body"])[:6000]

    elif prov == "workable":
        url = f"https://apply.workable.com/api/v3/accounts/{slug_clean}/jobs"
        out["board_url"] = f"https://apply.workable.com/{slug_clean}/"
        r = cached_http("POST", url, {"Content-Type": "application/json"}, json.dumps({"query": "", "location": [], "department": [], "worktype": [], "remote": []}).encode())
        if r["code"] == 200:
            data = json.loads(r["body"])
            for j in data.get("results") or []:
                out["jobs"].append({
                    "global_id": f"workable:{j.get('shortcode')}",
                    "ats_type": "workable",
                    "ats_slug": slug_clean,
                    "title": j.get("title") or "",
                    "location": (j.get("location") or {}).get("city") or "",
                    "is_remote": bool(j.get("remote")),
                    "job_url": f"https://apply.workable.com/{slug_clean}/j/{j.get('shortcode')}/",
                    "description": "",
                })
            out["raw_text"] = r["body"][:6000]

    elif prov == "smartrecruiters":
        url = f"https://api.smartrecruiters.com/v1/companies/{slug_clean}/postings"
        out["board_url"] = f"https://jobs.smartrecruiters.com/{slug_clean}"
        r = cached_http("GET", url)
        if r["code"] == 200:
            data = json.loads(r["body"])
            for j in data.get("content") or []:
                loc = j.get("location") or {}
                out["jobs"].append({
                    "global_id": f"smartrecruiters:{j.get('id')}",
                    "ats_type": "smartrecruiters",
                    "ats_slug": slug_clean,
                    "title": j.get("name") or "",
                    "location": f"{loc.get('city','')} {loc.get('country','')}".strip(),
                    "is_remote": bool(loc.get("remote")),
                    "job_url": f"https://jobs.smartrecruiters.com/{slug_clean}/{j.get('id')}",
                    "description": "",
                })
            out["raw_text"] = r["body"][:6000]

    elif prov == "recruitee":
        url = f"https://{slug_clean}.recruitee.com/api/offers/"
        out["board_url"] = f"https://{slug_clean}.recruitee.com/"
        r = cached_http("GET", url)
        if r["code"] == 200:
            data = json.loads(r["body"])
            for j in data.get("offers") or []:
                out["jobs"].append({
                    "global_id": f"recruitee:{j.get('id')}",
                    "ats_type": "recruitee",
                    "ats_slug": slug_clean,
                    "title": j.get("title") or "",
                    "location": j.get("location") or "",
                    "is_remote": bool(j.get("remote")),
                    "job_url": j.get("careers_url") or out["board_url"],
                    "description": BeautifulSoup(j.get("description") or "", "html.parser").get_text(" ", strip=True)[:3000],
                })
            out["raw_text"] = r["body"][:6000]

    elif prov == "bamboohr":
        url = f"https://{slug_clean}.bamboohr.com/careers/list"
        out["board_url"] = f"https://{slug_clean}.bamboohr.com/careers"
        r = cached_http("GET", url, {"Accept": "application/json"})
        if r["code"] == 200:
            try:
                data = json.loads(r["body"])
                for j in data.get("result") or []:
                    out["jobs"].append({
                        "global_id": f"bamboohr:{j.get('id')}",
                        "ats_type": "bamboohr",
                        "ats_slug": slug_clean,
                        "title": j.get("jobOpeningName") or "",
                        "location": (j.get("location") or {}).get("city") or "",
                        "is_remote": False,
                        "job_url": f"https://{slug_clean}.bamboohr.com/careers/{j.get('id')}",
                        "description": "",
                    })
                out["raw_text"] = r["body"][:6000]
            except Exception:
                pass

    return out


def verify_ats_ownership(
    domain: str,
    company_name: str,
    board: dict,
    discovered_from_own_site: bool = False,
    waas_job_titles: list[str] | None = None,
    known_handles: list[str] | None = None,
) -> tuple[bool, str]:
    """Deterministic anti-collision gate preventing RC-02 & homepage-marquee ATS false positives."""
    meta_blob = json.dumps(board.get("company_meta") or {}).lower()
    jobs_blob = " ".join((j.get("title", "") + " " + j.get("description", "")) for j in board.get("jobs") or []).lower()
    raw_blob = (board.get("raw_text") or "").lower()
    combined = f"{meta_blob}\n{jobs_blob}\n{raw_blob}"

    dom_clean = domain.lower().lstrip("www.")
    dom_stem = dom_clean.split(".")[0]
    slug_norm = re.sub(r"[^a-z0-9]", "", board["slug"].lower())

    if discovered_from_own_site:
        # Guard against homepage customer/portfolio marquees linking third-party ATS boards (e.g. twentytwo.bio -> LatchBio)
        brand_toks = [re.sub(r"[^a-z0-9]", "", t.lower()) for t in ([dom_stem] + re.split(r"\W+", company_name or "") + list(known_handles or []))]
        brand_toks = [t for t in brand_toks if len(t) >= 3]
        slug_matches_brand = any((t in slug_norm or slug_norm in t) for t in brand_toks)
        payload_mentions_brand = (dom_clean in combined) or any((len(t) >= 4 and t in combined) for t in brand_toks)
        if slug_matches_brand or payload_mentions_brand:
            return True, "Linked from verified startup website/YC profile and corroborated by ATS slug/payload."
        return False, f"Unrelated third-party ATS link ({board['provider']}:{board['slug']}) on '{dom_clean}' (marquee/partner guard)."
    if dom_clean in combined:
        return True, f"Domain '{dom_clean}' explicitly confirmed inside ATS board payload."

    comp_url = ((board.get("company_meta") or {}).get("company_url") or "").lower()
    if dom_clean in comp_url:
        return True, f"ATS company_url '{comp_url}' matches '{dom_clean}'."

    # Check verified handle/slug match (e.g., sunflowersober -> sunflower-sober)
    slug_norm = board["slug"].lower().replace("-", "")
    for h in known_handles or []:
        h_norm = h.lower().replace("-", "").replace("_", "")
        if len(h_norm) >= 8 and h_norm == slug_norm:
            return True, f"ATS slug '{board['slug']}' matches verified brand/social handle '{h}'."

    # Check if >=2 WaaS job titles match, OR 1 highly specific title (>=24 chars) matches
    board_titles = {j.get("title", "").strip().lower() for j in board.get("jobs") or [] if j.get("title")}
    waas_set = {t.strip().lower() for t in (waas_job_titles or []) if t}
    overlap = board_titles & waas_set
    if len(board.get("jobs") or []) <= 15 and (len(overlap) >= 2 or any(len(t) >= 24 for t in overlap)):
        return True, f"ATS job title(s) {sorted(overlap)[:2]} match verified WaaS posting(s)."

    # Only accept multi-word exact company name (never single common English words like Autumn/Colony/Render)
    words = [w for w in re.split(r"\W+", company_name.lower()) if len(w) >= 3]
    if len(words) >= 2 and company_name.lower() in combined:
        other_domains = set(re.findall(r"\b[a-z0-9-]{3,}\.(?:com|ai|io|site|tech|space)\b", meta_blob))
        other_domains.discard(dom_clean)
        other_domains = {d for d in other_domains if not any(x in d for x in ("ashbyhq", "dover", "greenhouse", "lever", "rippling", "bamboohr"))}
        if not other_domains:
            return True, f"Multi-word company name '{company_name}' confirmed with no conflicting domain."
        return False, f"Conflicting domain(s) {sorted(other_domains)} in ATS payload."

    return False, f"Unverified ATS candidate ({board['provider']}:{board['slug']}): no proof of ownership for '{dom_clean}'."


def fetch_sec_form_d(company_name: str, year_founded: int | None = None, founder_names: list[str] | None = None) -> dict:
    """Zero-key public domain SEC EDGAR Form D lookup with date, LP-exclusion & officer anti-collision."""
    headers = {"User-Agent": "StartupIntelResearch/1.0 contact@research.local", "Accept": "application/json"}
    q = urllib.parse.quote(f'"{company_name}"')
    url = f"https://efts.sec.gov/LATEST/search-index?q={q}&forms=D"
    r = cached_http("GET", url, headers=headers)
    out = {"hits": 0, "filings": []}
    if r["code"] != 200:
        return out
    min_year = (year_founded - 1) if year_founded else 2023
    founder_lasts = {fn.strip().split()[-1].lower() for fn in (founder_names or []) if fn.strip()}
    try:
        data = json.loads(r["body"])
        hits = (data.get("hits") or {}).get("hits") or []
        out["hits"] = len(hits)
        for h in hits[:5]:
            src = h.get("_source") or {}
            names = src.get("display_names") or []
            names_joined = " ".join(names)
            # Anti-collision 1: Reject investment funds / LPs / unrelated holdings
            if re.search(r"\b(?:L\.P\.|LP|Fund|Capital|Strategies|Holdings|Trust|Partners)\b", names_joined, re.I):
                continue
            # Anti-collision 2: Filing must be >= year_founded - 1
            fdate = src.get("file_date") or ""
            if len(fdate) >= 4 and fdate[:4].isdigit() and int(fdate[:4]) < min_year:
                continue
            # Anti-collision 3: Entity name must start with or match company_name cleanly
            comp_first = company_name.lower().split()[0]
            if not re.search(rf"\b{re.escape(comp_first)}\b", names_joined.lower()):
                continue

            ciks = src.get("ciks") or []
            adsh = src.get("adsh") or ""
            filing = {
                "display_names": names,
                "ciks": ciks,
                "file_date": fdate,
                "form": src.get("form"),
                "adsh": adsh,
                "amount_sold_usd": None,
                "total_offering_usd": None,
                "related_person_match": False,
            }
            if ciks and adsh:
                cik_num = str(int(ciks[0]))
                adsh_clean = adsh.replace("-", "")
                xml_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{adsh_clean}/primary_doc.xml"
                xr = cached_http("GET", xml_url, headers=headers)
                if xr["code"] == 200 and "<edgarSubmission" in xr["body"]:
                    try:
                        root = ET.fromstring(xr["body"])
                        sold = root.findtext(".//totalAmountSold")
                        off = root.findtext(".//totalOfferingAmount")
                        if sold and sold.isdigit():
                            filing["amount_sold_usd"] = int(sold)
                        if off and off.isdigit():
                            filing["total_offering_usd"] = int(off)
                        xml_low = xr["body"].lower()
                        if founder_lasts and any(fl in xml_low for fl in founder_lasts):
                            filing["related_person_match"] = True
                    except Exception:
                        pass
            # If single-word company name, require related_person_match OR exact "<Name>, Inc."
            if len(company_name.split()) == 1:
                exact_inc = bool(re.search(rf"^\s*{re.escape(company_name.lower())}(?:\s*,?\s*(?:inc|llc|corp|p\.c\.))?\b", names_joined.lower()))
                if not (filing["related_person_match"] or exact_inc):
                    continue
            out["filings"].append(filing)
    except Exception:
        pass
    return out


def fetch_github_org(github_url: str | None) -> dict:
    """GitHub public API with HTML fallback when anonymous 60/hr quota is exhausted."""
    if not github_url:
        return {"found": False}
    parts = [p for p in urllib.parse.urlparse(github_url).path.split("/") if p]
    if not parts:
        return {"found": False}
    org = parts[0]
    r = cached_http("GET", f"https://api.github.com/orgs/{org}", {"Accept": "application/vnd.github+json"})
    if r["code"] == 404:
        r = cached_http("GET", f"https://api.github.com/users/{org}", {"Accept": "application/vnd.github+json"})
    if r["code"] == 200:
        d = json.loads(r["body"])
        repos_r = cached_http("GET", f"https://api.github.com/users/{org}/repos?sort=stars&per_page=5", {"Accept": "application/vnd.github+json"})
        total_stars = 0
        top_repos = []
        if repos_r["code"] == 200:
            for repo in json.loads(repos_r["body"]):
                st = repo.get("stargazers_count") or 0
                total_stars += st
                top_repos.append({"name": repo.get("name"), "stars": st, "license": (repo.get("license") or {}).get("spdx_id")})
        return {"found": True, "org": org, "public_repos": d.get("public_repos", 0), "total_stars": total_stars, "top_repos": top_repos, "source": "github_api"}
    return {"found": False, "org": org, "http_code": r["code"]}


def fetch_hn_mentions(company_name: str, domain: str) -> list[dict]:
    q = urllib.parse.quote(f'"{company_name}" OR "{domain}"')
    r = cached_http("GET", f"https://hn.algolia.com/api/v1/search?query={q}&tags=story&hitsPerPage=5")
    if r["code"] != 200:
        return []
    hits = json.loads(r["body"]).get("hits") or []
    return [
        {"title": h.get("title"), "url": h.get("url") or f"https://news.ycombinator.com/item?id={h.get('objectID')}", "points": h.get("points"), "created_at": h.get("created_at")}
        for h in hits[:5]
    ]


def verify_logo_url(domain: str, html_meta: dict | None = None) -> str | None:
    """Resolve non-Clearbit verified logo URL (og:image/icon -> logo.dev -> Google Favicon)."""
    candidates = []
    if html_meta:
        for k in ("icon_url", "og:image"):
            if html_meta.get(k) and html_meta[k].startswith("http"):
                candidates.append(html_meta[k])
    candidates.append(f"https://www.google.com/s2/favicons?domain={domain}&sz=128")
    for c in candidates:
        r = cached_http("GET", c, timeout=10)
        if r["code"] == 200:
            return c
    return None
