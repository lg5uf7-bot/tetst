"""All 12 ATS API normalizers, embed/link detector, and >=90% deterministic code rules."""
from __future__ import annotations

import html
import re
from typing import Any

import httpx
from lxml import etree
from selectolax.lexbor import LexborHTMLParser

from src.schemas import JobRecord

ATS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ashby", re.compile(r"(?:jobs\.ashbyhq\.com/|api\.ashbyhq\.com/posting-api/job-board/)([a-zA-Z0-9.%_-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:-api)?(?:\.eu)?\.greenhouse\.io/(?:v1/boards/|embed/job_board(?:/js)?\?for=)?([a-zA-Z0-9._-]+)", re.I)),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([a-zA-Z0-9._-]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("recruitee", re.compile(r"([a-zA-Z0-9-]+)\.recruitee\.com", re.I)),
    ("teamtailor", re.compile(r"([a-zA-Z0-9.-]+)\.teamtailor\.com", re.I)),
    ("personio", re.compile(r"([a-zA-Z0-9-]+)\.jobs\.personio\.(?:de|com)", re.I)),
    ("bamboohr", re.compile(r"([a-zA-Z0-9-]+)\.bamboohr\.com/careers", re.I)),
    ("rippling", re.compile(r"ats\.rippling\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("breezy", re.compile(r"([a-zA-Z0-9-]+)\.breezy\.hr", re.I)),
    ("gem", re.compile(r"jobs\.gem\.com/([a-zA-Z0-9._-]+)", re.I)),
    ("dover", re.compile(r"(?:app|jobs)\.dover\.com/(?:jobs/|apply/)?([a-zA-Z0-9._-]+)", re.I)),
    ("workday", re.compile(r"([a-zA-Z0-9-]+\.wd\d+\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?[a-zA-Z0-9_-]+)", re.I)),
    ("pinpoint", re.compile(r"([a-zA-Z0-9-]+)\.pinpointhq\.com", re.I)),
    ("successfactors", re.compile(r"career\d*\.successfactors\.(?:com|eu)/career\?(?:[^\"'\s]*&)?company=([a-zA-Z0-9._-]+)", re.I)),
]

SKIP_SLUGS = {"embed", "api", "v1", "v2", "jobs", "careers", "apply", "www"}

SALARY_RE = re.compile(
    r"(\$|USD\s*|£|€)\s*(\d{2,3}(?:[,\.]\d{3})+|\d{2,3}k)\s*(?:-|–|—|to)\s*(?:\$|USD\s*|£|€)?\s*(\d{2,3}(?:[,\.]\d{3})+|\d{2,3}k)",
    re.I,
)
SINGLE_SALARY_RE = re.compile(
    r"(?:minimum|starting|base)\s+(?:gross\s+)?(?:annual\s+)?salary\s+(?:is|of|:)\s*(\$|USD\s*|£|€)\s*(\d{2,3}(?:[,\.]\d{3})+|\d{2,3}k)",
    re.I,
)


def clean_html_text(raw: str | None) -> str:
    if not raw:
        return ""
    u = html.unescape(raw)
    if "<" in u and ">" in u:
        u = LexborHTMLParser(u).text(separator=" ")
    return " ".join(u.split())


def _parse_money(tok: str) -> int | None:
    t = tok.lower().replace(",", "").strip()
    if re.fullmatch(r"\d{2,3}\.\d{3}", t):
        t = t.replace(".", "")
    if t.endswith("k"):
        return int(float(t[:-1]) * 1000)
    try:
        v = int(t)
        return v if 15000 <= v <= 1500000 else None
    except ValueError:
        return None


def extract_salary_from_text(text: str) -> tuple[int | None, int | None, str | None]:
    m = SALARY_RE.search(text or "")
    if m:
        sym, lo, hi = m.group(1).strip(), _parse_money(m.group(2)), _parse_money(m.group(3))
        if lo and hi and lo <= hi:
            curr = "USD" if sym.startswith("$") or "usd" in sym.lower() else ("GBP" if sym == "£" else "EUR")
            return lo, hi, curr
    m1 = SINGLE_SALARY_RE.search(text or "")
    if m1:
        sym, lo = m1.group(1).strip(), _parse_money(m1.group(2))
        if lo:
            curr = "USD" if sym.startswith("$") or "usd" in sym.lower() else ("GBP" if sym == "£" else "EUR")
            return lo, None, curr
    return None, None, None


def code_infer_role_family(title: str, dept: str | None, team: str | None) -> tuple[str | None, str]:
    t = (title or "").lower()
    d = f"{dept or ''} {team or ''}".lower()
    if any(k in t for k in ("support engineer", "solutions engineer", "customer solution", "solution architect", "solutions architect", "developer relations", "account executive", "account manager", "account management", "sales", "bdr", "sdr", "customer success", "customer support", "customer experience", "field maintenance support", "demand generation", "marketing", "growth", "partnerships", "partner manager", "country manager")):
        return "gtm_sales", "code_title"
    if any(k in t for k in ("machine learning", "ml engineer", "ai engineer", "research scientist", "data scientist", "ai platform", "applied ai")):
        return "ai_ml", "code_title"
    if re.search(r"\b(software|backend|frontend|full[\s-]?stack|devops|sre|site reliability|platform|infrastructure|security|python|golang|rust|electrical|controls|geotechnical|civil|qa|manufacturing|data|antenna|rf\s*test|mechanical|mechatronics|robotics|hardware|firmware|embedded|systems|founding)\s+(engineer|enginer|developer)\b", t) or "director, engineering" in t or "ingénieur" in t or "ingeniero" in t:
        return "engineering", "code_title"
    if any(k in t for k in ("product manager", "product designer", "systems designer", "communication designer", "ux ", "ui/ux", "technical program manager", "pmo lead")):
        return "product_design", "code_title"
    if any(k in t for k in ("recruiter", "talent", "accountant", "finance", "compensation", "legal", "compliance", "aml", "anti money", "employer branding", "administrative", "people", "hr ", "operations", "operaciones", "operações", "freight", "airfreight", "ocean", "customs", "douane", "procurement", "supply chain", "pricing associate", "production operator", "area manager", "chief of staff")):
        return "operations_people", "code_title"
    if any(k in d for k in ("go to market", "demand generation", "marketing", "business development", "sales", "success", "customer experience", "account management", "partnerships", "brand & growth", "revenue")):
        return "gtm_sales", "code_dept"
    if any(k in d for k in ("people", "legal", "finance", "operations", "production", "fulfillment", "freight", "customs", "trade advisory", "g&a", "corporate affairs")):
        return "operations_people", "code_dept"
    if ("engineering" in d or "hardware" in d) and "support" not in t:
        return "engineering", "code_dept"
    return None, "needs_model"


def code_infer_seniority(title: str) -> tuple[str | None, str]:
    t = (title or "").lower()
    if re.search(r"\b(intern|new grad|junior|jr\.?)\b", t):
        return "junior_intern", "code_title"
    if re.search(r"\b(vp|vice president|director|head of|chief|manager)\b", t):
        return "manager_exec", "code_title"
    if re.search(r"\b(staff|principal|lead|architect|iii|iv)\b", t):
        return "staff_lead", "code_title"
    if re.search(r"\b(senior|sr\.?|intermediate|ii)\b", t):
        return "senior", "code_title"
    return None, "needs_model"


def code_infer_workplace(raw_wp: str | None, is_remote: bool | None, loc: str | None, desc: str = "") -> tuple[str | None, str]:
    if raw_wp and raw_wp.strip().lower() in ("remote", "hybrid", "onsite", "on-site"):
        return ("onsite" if "site" in raw_wp.lower() else raw_wp.strip().lower()), "code_ats"
    l = (loc or "").lower()
    if "hybrid" in l:
        return "hybrid", "code_loc"
    if "remote" in l or is_remote is True:
        return "remote", "code_loc"
    dl = (desc or "").lower()
    if "location: remote" in dl or "fully remote" in dl or "100% remote" in dl or "remote-first" in dl or "remote first" in dl or "remote working opportunities" in dl or ", or remote" in dl:
        return "remote", "code_desc"
    if "on-site" in dl or "onsite" in dl or "in-office" in dl or "in person" in dl:
        return "onsite", "code_desc"
    if "hybrid" in dl:
        return "hybrid", "code_desc"
    return None, "needs_model"


def infer_country_iso(country_raw: str | None, loc_raw: str | None) -> str | None:
    c = (country_raw or "").strip().lower()
    l = (loc_raw or "").strip().lower()
    if c in ("usa", "us", "united states", "united states of america") or re.search(r",\s*(ca|ny|tx|wa|co|ma|il|fl|va|nc|ga)\b", l):
        return "US"
    if c in ("uk", "gb", "united kingdom") or "london" in l:
        return "GB"
    if c in ("ca", "canada") or any(k in l for k in ("toronto", "vancouver", "montreal")):
        return "CA"
    if c in ("de", "germany") or any(k in l for k in ("berlin", "munich")):
        return "DE"
    return country_raw[:2].upper() if country_raw and len(country_raw) == 2 else None


def detect_ats_from_links(links: list[str], raw_html: str = "") -> tuple[str | None, str | None]:
    for item in links:
        if not item:
            continue
        for prov, pat in ATS_PATTERNS:
            m = pat.search(item)
            if m:
                slug = m.group(1).strip("/")
                if slug.lower() not in SKIP_SLUGS and len(slug) > 1:
                    return prov, slug
    if raw_html:
        for prov, pat in ATS_PATTERNS:
            m = pat.search(raw_html)
            if m:
                slug = m.group(1).strip("/")
                if slug.lower() not in SKIP_SLUGS and len(slug) > 1:
                    return prov, slug
    return None, None


def _finalize_job(
    *,
    ats: str,
    slug: str,
    domain: str,
    ats_id: str,
    title: str,
    url: str,
    apply_url: str,
    dept: str | None = None,
    team: str | None = None,
    emp_type: str | None = None,
    loc: str | None = None,
    country_raw: str | None = None,
    region: str | None = None,
    raw_wp: str | None = None,
    is_remote: bool | None = None,
    sal_min: int | None = None,
    sal_max: int | None = None,
    curr: str | None = None,
    posted_at: str | None = None,
    desc: str = "",
) -> JobRecord:
    if not sal_min:
        sal_min, sal_max, curr = extract_salary_from_text(desc)
    role_f, role_src = code_infer_role_family(title, dept, team)
    sen, sen_src = code_infer_seniority(title)
    wp, wp_src = code_infer_workplace(raw_wp, is_remote, loc, desc)
    sal_status = "listed" if sal_min else "not_listed"
    sal_summary = f"{curr or ''} {sal_min:,}-{sal_max:,}".strip() if sal_min and sal_max else None

    job = JobRecord(
        global_id=f"{ats}:{slug}:{ats_id}",
        startup_domain=domain,
        ats_type=ats,
        ats_slug=slug,
        ats_id=ats_id,
        url=url or apply_url,
        apply_url=apply_url or url,
        title=title.strip(),
        department=dept,
        team=team,
        role_family=role_f,
        seniority=sen,
        employment_type=emp_type,
        workplace_type=wp,
        is_remote=bool(is_remote) or wp == "remote",
        location_raw=loc,
        country_iso=infer_country_iso(country_raw, loc),
        region=region,
        salary_currency=curr,
        salary_period="yearly" if sal_min and sal_min >= 20000 else None,
        salary_min=sal_min,
        salary_max=sal_max,
        salary_summary=sal_summary,
        salary_status=sal_status,
        offers_equity=any(k in desc.lower() for k in ("equity", "stock options", "rsu")),
        description_plain=desc,
        data_sources=[f"ats:{ats}"],
        field_sources={
            "role_family": role_src,
            "seniority": sen_src,
            "workplace_type": wp_src,
            "salary": "code_ats_or_text" if sal_min else "source_omitted",
        },
        posted_at=posted_at,
    )
    job.compute_hash()
    return job


# --- Per-ATS Normalizers ---

def normalize_ashby(domain: str, slug: str, payload: dict[str, Any]) -> list[JobRecord]:
    out = []
    for j in payload.get("jobs") or []:
        comp = j.get("compensation") or {}
        smin = smax = curr = None
        for sc in (comp.get("summaryComponents") or []) if isinstance(comp, dict) else []:
            if sc.get("compensationType") == "Salary":
                smin = int(sc["minValue"]) if sc.get("minValue") else None
                smax = int(sc["maxValue"]) if sc.get("maxValue") else None
                curr = sc.get("currencyCode")
                break
        addr = (j.get("address") or {}).get("postalAddress") or {}
        out.append(_finalize_job(
            ats="ashby", slug=slug, domain=domain, ats_id=str(j["id"]),
            title=j.get("title") or "", url=j.get("jobUrl") or "", apply_url=j.get("applyUrl") or "",
            dept=j.get("department"), team=j.get("team"), emp_type=j.get("employmentType"),
            loc=j.get("location"), country_raw=addr.get("addressCountry"), region=addr.get("addressRegion"),
            raw_wp=j.get("workplaceType"), is_remote=j.get("isRemote"),
            sal_min=smin, sal_max=smax, curr=curr, posted_at=j.get("publishedAt"),
            desc=clean_html_text(j.get("descriptionPlain") or j.get("descriptionHtml") or ""),
        ))
    return out


def normalize_greenhouse(domain: str, slug: str, payload: dict[str, Any]) -> list[JobRecord]:
    out = []
    for j in payload.get("jobs") or []:
        smin = smax = None
        for md in j.get("metadata") or []:
            if not isinstance(md, dict) or not md.get("value"):
                continue
            nm = (md.get("name") or "").lower()
            if "start of entry" in nm or "min" in nm:
                try: smin = int(float(str(md["value"]).replace(",", "")))
                except Exception: pass
            if "max of mature" in nm or "max" in nm:
                try: smax = int(float(str(md["value"]).replace(",", "")))
                except Exception: pass
        depts = j.get("departments") or []
        dept = depts[0].get("name") if depts and isinstance(depts[0], dict) else None
        loc = (j.get("location") or {}).get("name")
        out.append(_finalize_job(
            ats="greenhouse", slug=slug, domain=domain, ats_id=str(j["id"]),
            title=j.get("title") or "", url=j.get("absolute_url") or "", apply_url=j.get("absolute_url") or "",
            dept=dept, loc=loc,
            sal_min=smin, sal_max=smax, curr="USD" if smin else None,
            posted_at=j.get("first_published") or j.get("updated_at"),
            desc=clean_html_text(j.get("content") or ""),
        ))
    return out


def normalize_lever(domain: str, slug: str, payload: list[dict[str, Any]]) -> list[JobRecord]:
    out = []
    for j in payload:
        cats = j.get("categories") or {}
        sal = j.get("salaryRange") or {}
        dept = cats.get("department") or cats.get("team")
        out.append(_finalize_job(
            ats="lever", slug=slug, domain=domain, ats_id=str(j["id"]),
            title=j.get("text") or "", url=j.get("hostedUrl") or "", apply_url=j.get("applyUrl") or "",
            dept=dept, team=cats.get("team"), emp_type=cats.get("commitment"),
            loc=cats.get("location"), country_raw=j.get("country"), raw_wp=j.get("workplaceType"),
            sal_min=sal.get("min"), sal_max=sal.get("max"), curr=sal.get("currency"),
            posted_at=str(j.get("createdAt")) if j.get("createdAt") else None,
            desc=clean_html_text(j.get("descriptionPlain") or j.get("description") or ""),
        ))
    return out


def normalize_recruitee(domain: str, slug: str, payload: dict[str, Any]) -> list[JobRecord]:
    out = []
    for j in payload.get("offers") or []:
        wp = "remote" if j.get("remote") else ("hybrid" if j.get("hybrid") else ("onsite" if j.get("on_site") else None))
        sal = j.get("salary") or {}
        out.append(_finalize_job(
            ats="recruitee", slug=slug, domain=domain, ats_id=str(j["id"]),
            title=j.get("title") or "", url=j.get("careers_url") or "", apply_url=j.get("careers_apply_url") or "",
            dept=j.get("department"), emp_type=j.get("employment_type_code"),
            loc=j.get("location"), country_raw=j.get("country_code") or j.get("country"), region=j.get("state_name"),
            raw_wp=wp, is_remote=j.get("remote"),
            sal_min=sal.get("min"), sal_max=sal.get("max"), curr=sal.get("currency"),
            posted_at=j.get("published_at"),
            desc=clean_html_text(f"{j.get('description') or ''} {j.get('requirements') or ''}"),
        ))
    return out


def normalize_teamtailor_rss(domain: str, slug: str, xml_bytes: bytes) -> list[JobRecord]:
    root = etree.fromstring(xml_bytes)
    ns = {"tt": "https://teamtailor.com/locations"}
    out = []
    for it in root.findall(".//item"):
        raw_desc = it.findtext("description") or ""
        desc = clean_html_text(raw_desc)
        loc = " ".join((it.findtext("tt:locations", namespaces=ns) or "").split())
        if not loc:
            # Extract from raw HTML paragraph / line before collapsing newlines
            m_raw = re.search(r"Location:\s*([^<\n\r]+)", raw_desc)
            if m_raw:
                loc = " ".join(m_raw.group(1).split())[:80]
            else:
                m = re.search(r"Location:\s*([^\n]+?)(?:\s+About|\s+Reports|\s{2,}|$)", desc)
                if m:
                    loc = m.group(1).strip()[:80]
        guid = it.findtext("guid") or it.findtext("link") or ""
        rem_st = it.findtext("remoteStatus")
        out.append(_finalize_job(
            ats="teamtailor", slug=slug, domain=domain, ats_id=guid.split("/")[-1],
            title=it.findtext("title") or "", url=it.findtext("link") or "", apply_url=it.findtext("link") or "",
            dept=it.findtext("tt:department", namespaces=ns), loc=loc or None,
            raw_wp=rem_st, is_remote="remote" in (rem_st or "").lower(),
            posted_at=it.findtext("pubDate"), desc=desc,
        ))
    return out


def normalize_personio_xml(domain: str, slug: str, xml_bytes: bytes) -> list[JobRecord]:
    root = etree.fromstring(xml_bytes)
    out = []
    for p in root.findall("position"):
        jid = p.findtext("id") or ""
        u = f"https://{slug}.jobs.personio.de/job/{jid}"
        out.append(_finalize_job(
            ats="personio", slug=slug, domain=domain, ats_id=jid,
            title=p.findtext("name") or "", url=u, apply_url=u,
            dept=p.findtext("department"), team=p.findtext("occupationCategory"),
            emp_type=p.findtext("employmentType"), loc=p.findtext("office"),
            desc=clean_html_text(p.findtext("jobDescriptionCombined") or ""),
        ))
    return out


async def fetch_ats_jobs(client: httpx.AsyncClient, domain: str, prov: str, slug: str, max_details: int = 50) -> tuple[int, list[JobRecord]]:
    """Fetch and normalize jobs from any of the 12 supported ATS platforms."""
    try:
        if prov == "ashby":
            r = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true", timeout=15)
            return r.status_code, normalize_ashby(domain, slug, r.json()) if r.status_code == 200 else []

        if prov == "greenhouse":
            r = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true", timeout=15)
            return r.status_code, normalize_greenhouse(domain, slug, r.json()) if r.status_code == 200 else []

        if prov == "lever":
            r = await client.get(f"https://api.lever.co/v0/postings/{slug}?mode=json", timeout=15)
            return r.status_code, normalize_lever(domain, slug, r.json()) if r.status_code == 200 and isinstance(r.json(), list) else []

        if prov == "recruitee":
            r = await client.get(f"https://{slug}.recruitee.com/api/offers/", timeout=15)
            return r.status_code, normalize_recruitee(domain, slug, r.json()) if r.status_code == 200 else []

        if prov == "teamtailor":
            r = await client.get(f"https://{slug}.teamtailor.com/jobs.rss", timeout=15)
            return r.status_code, normalize_teamtailor_rss(domain, slug, r.content) if r.status_code == 200 else []

        if prov == "personio":
            for tld in ("de", "com"):
                r = await client.get(f"https://{slug}.jobs.personio.{tld}/xml?language=en", timeout=15)
                if r.status_code == 200 and b"<workzag-jobs" in r.content[:200]:
                    return 200, normalize_personio_xml(domain, slug, r.content)
            return 404, []

        if prov == "smartrecruiters":
            r = await client.get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=50", timeout=15)
            if r.status_code != 200:
                return r.status_code, []
            out = []
            for j in (r.json().get("content") or [])[:max_details]:
                det = await client.get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{j['id']}", timeout=10)
                secs = (det.json().get("jobAd") or {}).get("sections") or {} if det.status_code == 200 else {}
                desc = clean_html_text(" ".join((secs.get(k) or {}).get("text", "") for k in ("jobDescription", "qualifications", "additionalInformation")))
                loc = j.get("location") or {}
                loc_s = ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
                u = f"https://jobs.smartrecruiters.com/{slug}/{j['id']}"
                out.append(_finalize_job(
                    ats="smartrecruiters", slug=slug, domain=domain, ats_id=str(j["id"]),
                    title=j.get("name") or "", url=u, apply_url=u,
                    dept=(j.get("department") or {}).get("label"), team=(j.get("function") or {}).get("label"),
                    emp_type=(j.get("typeOfEmployment") or {}).get("label"),
                    loc=loc_s or None, country_raw=loc.get("country"), is_remote=loc.get("remote"),
                    posted_at=j.get("releasedDate"), desc=desc,
                ))
            return 200, out

        if prov == "workable":
            r = await client.post(f"https://apply.workable.com/api/v3/accounts/{slug}/jobs", json={"query": "", "department": [], "location": []}, timeout=15)
            if r.status_code != 200:
                return r.status_code, []
            out = []
            for j in (r.json().get("results") or [])[:max_details]:
                sc = j["shortcode"]
                det = await client.get(f"https://apply.workable.com/api/v2/accounts/{slug}/jobs/{sc}", timeout=10)
                dj = det.json() if det.status_code == 200 else {}
                desc = clean_html_text(" ".join(str(dj.get(k) or "") for k in ("description", "requirements", "benefits")))
                loc = j.get("location") or {}
                loc_s = ", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
                depts = j.get("department") or []
                u = f"https://apply.workable.com/{slug}/j/{sc}/"
                out.append(_finalize_job(
                    ats="workable", slug=slug, domain=domain, ats_id=sc,
                    title=j.get("title") or "", url=u, apply_url=u,
                    dept=depts[0] if isinstance(depts, list) and depts else None,
                    emp_type=j.get("type"), loc=loc_s or None, country_raw=loc.get("country"),
                    raw_wp=j.get("workplace"), is_remote=j.get("remote"),
                    posted_at=j.get("published"), desc=desc,
                ))
            return 200, out

        if prov == "bamboohr":
            r = await client.get(f"https://{slug}.bamboohr.com/careers/list", headers={"Accept": "application/json"}, timeout=15)
            if r.status_code != 200 or not r.text.lstrip().startswith("{"):
                return r.status_code, []
            out = []
            for j in (r.json().get("result") or [])[:max_details]:
                det = await client.get(f"https://{slug}.bamboohr.com/careers/{j['id']}/detail", headers={"Accept": "application/json"}, timeout=10)
                dj = (det.json().get("result") or {}).get("jobOpening") or {} if det.status_code == 200 else {}
                loc = j.get("location") or {}
                loc_s = ", ".join(x for x in (loc.get("city"), loc.get("state"), loc.get("country")) if x)
                u = dj.get("jobOpeningShareUrl") or f"https://{slug}.bamboohr.com/careers/{j['id']}"
                out.append(_finalize_job(
                    ats="bamboohr", slug=slug, domain=domain, ats_id=str(j["id"]),
                    title=j.get("jobOpeningName") or "", url=u, apply_url=u,
                    dept=j.get("departmentLabel"), emp_type=j.get("employmentStatusLabel"),
                    loc=loc_s or None, country_raw=loc.get("country"), is_remote=j.get("isRemote"),
                    posted_at=dj.get("datePosted"), desc=clean_html_text(dj.get("description") or ""),
                ))
            return 200, out

        if prov == "rippling":
            r = await client.get(f"https://api.rippling.com/platform/api/ats/v2/board/{slug}/jobs", timeout=15)
            if r.status_code != 200:
                return r.status_code, []
            out = []
            for j in (r.json().get("items") or [])[:max_details]:
                det = await client.get(f"https://api.rippling.com/platform/api/ats/v2/board/{slug}/jobs/{j['id']}", timeout=10)
                dj = det.json() if det.status_code == 200 else {}
                raw_desc = dj.get("description")
                desc = clean_html_text(" ".join(str(v) for v in raw_desc.values()) if isinstance(raw_desc, dict) else str(raw_desc or ""))
                locs = j.get("locations") or []
                loc0 = locs[0] if locs else {}
                wp = loc0.get("workplaceType")
                out.append(_finalize_job(
                    ats="rippling", slug=slug, domain=domain, ats_id=str(j["id"]),
                    title=j.get("name") or "", url=j.get("url") or "", apply_url=j.get("url") or "",
                    dept=(j.get("department") or {}).get("name"),
                    loc=loc0.get("name"), country_raw=loc0.get("country"),
                    raw_wp=wp, is_remote=wp == "REMOTE", desc=desc,
                ))
            return 200, out

        if prov == "breezy":
            r = await client.get(f"https://{slug}.breezy.hr/json", timeout=15)
            if r.status_code != 200 or not isinstance(r.json(), list):
                return r.status_code, []
            out = []
            for j in r.json()[:max_details]:
                det = await client.get(j["url"], timeout=10) if j.get("url") else None
                desc = ""
                if det and det.status_code == 200:
                    t = LexborHTMLParser(det.text)
                    el = t.css_first(".description") or t.body
                    desc = " ".join(el.text(separator=" ").split()) if el else ""
                loc = j.get("location") or {}
                out.append(_finalize_job(
                    ats="breezy", slug=slug, domain=domain, ats_id=str(j["id"]),
                    title=j.get("name") or "", url=j.get("url") or "", apply_url=j.get("url") or "",
                    dept=j.get("department"), emp_type=(j.get("type") or {}).get("name"),
                    loc=loc.get("name"), country_raw=(loc.get("country") or {}).get("id"),
                    is_remote=loc.get("is_remote"), posted_at=j.get("published_date"), desc=desc,
                ))
            return 200, out

        if prov == "pinpoint":
            r = await client.get(f"https://{slug}.pinpointhq.com/postings.json", timeout=15)
            if r.status_code != 200:
                return r.status_code, []
            out = []
            for j in (r.json().get("data") or [])[:max_details]:
                loc = j.get("location") or {}
                loc_s = ", ".join(x for x in (loc.get("city"), loc.get("country")) if x) or loc.get("name")
                wp = "remote" if (j.get("workplace_type") or "").lower() == "remote" else (j.get("workplace_type") or None)
                u = j.get("url") or f"https://{slug}.pinpointhq.com/postings/{j.get('id')}"
                out.append(_finalize_job(
                    ats="pinpoint", slug=slug, domain=domain, ats_id=str(j["id"]),
                    title=j.get("title") or "", url=u, apply_url=u,
                    dept=(j.get("department") or {}).get("name") if isinstance(j.get("department"), dict) else j.get("department"),
                    emp_type=j.get("employment_type"),
                    loc=loc_s, raw_wp=wp, is_remote=(wp == "remote"),
                    sal_min=j.get("compensation_minimum"), sal_max=j.get("compensation_maximum"),
                    curr=j.get("compensation_currency"),
                    desc=clean_html_text(f"{j.get('description') or ''} {j.get('key_responsibilities') or ''}"),
                ))
            return 200, out

        if prov == "workday":
            # slug format: "{tenant}.wd{N}.myworkdayjobs.com/{board}" or "{tenant}.wd{N}.myworkdayjobs.com/en-US/{board}"
            parts = [p for p in slug.split("/") if p and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p)]
            host = parts[0] if parts else ""
            board = parts[1] if len(parts) > 1 else "External"
            tenant = host.split(".")[0]
            if not host or not tenant:
                return 404, []
            cxs_url = f"https://{host}/wday/cxs/{tenant}/{board}/jobs"
            r = await client.post(cxs_url, json={"appliedFacets": {}, "limit": min(max_details, 20), "offset": 0, "searchText": ""}, timeout=15)
            if r.status_code != 200:
                return r.status_code, []
            out = []
            for j in (r.json().get("jobPostings") or [])[:max_details]:
                ext = j.get("externalPath") or ""
                u = f"https://{host}/en-US/{board}{ext}" if ext else f"https://{host}/{board}"
                aid = (j.get("bulletFields") or [ext.split("/")[-1]])[0] or ext
                out.append(_finalize_job(
                    ats="workday", slug=slug, domain=domain, ats_id=str(aid),
                    title=j.get("title") or "", url=u, apply_url=u,
                    loc=j.get("locationsText"), posted_at=j.get("postedOn"),
                    desc=f"{j.get('title') or ''} {j.get('locationsText') or ''}".strip(),
                ))
            return 200, out

        if prov == "successfactors":
            jina_key = os.getenv("JINA_API_KEY")
            hdrs = {"Authorization": f"Bearer {jina_key}"} if jina_key else {}
            jr = await client.get(f"https://r.jina.ai/https://career4.successfactors.com/career?company={slug}", headers=hdrs, timeout=15)
            if jr.status_code != 200:
                return jr.status_code, []
            out = parse_markdown_careers(jr.text, domain, f"https://career4.successfactors.com/career?company={slug}")
            for j in out:
                j.ats_type = "successfactors"
                j.ats_slug = slug
                j.global_id = f"successfactors:{slug}:{j.ats_id}"
            return 200, out

        if prov in ("gem", "dover"):
            base = f"https://jobs.gem.com/{slug}" if prov == "gem" else f"https://app.dover.com/jobs/{slug}"
            jina_key = os.getenv("JINA_API_KEY")
            hdrs = {"Authorization": f"Bearer {jina_key}"} if jina_key else {}
            jr = await client.get(f"https://r.jina.ai/{base}", headers=hdrs, timeout=15)
            if jr.status_code != 200:
                return jr.status_code, []
            pat = re.compile(rf"\[([^\]]+)\]\((https://jobs\.gem\.com/{re.escape(slug)}/([a-zA-Z0-9_-]+))\)") if prov == "gem" else re.compile(rf"\[([^\]]+)\]\((https://(?:app|jobs)\.dover\.com/[^\)]+/([a-zA-Z0-9_-]+))\)")
            out = []
            for m in pat.finditer(jr.text):
                label, u, jid = m.group(1), m.group(2), m.group(3)
                wp = "hybrid" if "Hybrid" in label else ("remote" if "Remote" in label else ("onsite" if "On-site" in label else None))
                out.append(_finalize_job(
                    ats=prov, slug=slug, domain=domain, ats_id=jid,
                    title=label[:100], url=u, apply_url=u, loc=label, raw_wp=wp, is_remote=wp == "remote", desc=label,
                ))
            return 200, out
    except Exception:
        return 0, []
    return 404, []


def parse_markdown_careers(md_text: str, domain: str, careers_url: str) -> list[JobRecord]:
    """Fallback parser for custom /careers pages scraped as Markdown."""
    out: list[JobRecord] = []
    seen: set[str] = set()
    for m in re.finditer(r"\[([^\]]{4,90})\]\((https?://[^\)\s]+)\)", md_text or ""):
        label, link = m.group(1).strip(), m.group(2).strip()
        ll = link.lower()
        if any(k in ll for k in ("/jobs/", "/careers/", "/role/", "/position/", "/apply")) and link not in seen:
            seen.add(link)
            aid = link.rstrip("/").split("/")[-1][:40]
            out.append(_finalize_job(
                ats="custom_careers", slug=domain, domain=domain, ats_id=aid,
                title=label, url=link, apply_url=link, desc=label,
            ))
    return out

