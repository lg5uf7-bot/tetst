"""ATS Discovery (via kalil0321/ats-scrapers + Domain Proof) & Zero-LLM Job Normalizer."""

from __future__ import annotations

import asyncio
import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from ats_scrapers import find_company, get_scraper_for_url
from ats_scrapers.exceptions import ScraperError
from ats_scrapers.scrapers import ScraperRegistry, get_scraper
from flashtext import KeywordProcessor

from .free_tools import FreeToolkit, clean_domain

ATS_EMBED_PATTERNS = [
    ("ashby", re.compile(r"(?:jobs\.ashbyhq\.com|api\.ashbyhq\.com/posting-api/job-board)/([A-Za-z0-9_.-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:boards\.greenhouse\.io|job-boards\.greenhouse\.io|boards-api\.greenhouse\.io/v1/boards)/([A-Za-z0-9_.-]+)", re.I)),
    ("greenhouse", re.compile(r"boards\.greenhouse\.io/embed/job_board(?:\.js)?\?for=([A-Za-z0-9_.-]+)", re.I)),
    ("lever", re.compile(r"(?:jobs\.lever\.co|jobs\.eu\.lever\.co|api\.lever\.co/v0/postings)/([A-Za-z0-9_.-]+)", re.I)),
    ("rippling", re.compile(r"ats\.rippling\.com/(?:en-[A-Z]{2}/)?([A-Za-z0-9_.-]+)/jobs", re.I)),
    ("smartrecruiters", re.compile(r"(?:jobs\.smartrecruiters\.com|api\.smartrecruiters\.com/v1/companies)/([A-Za-z0-9_.-]+)", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9_.-]+)", re.I)),
    ("bamboohr", re.compile(r"([A-Za-z0-9_.-]+)\.bamboohr\.com/careers", re.I)),
    ("recruitee", re.compile(r"([A-Za-z0-9_.-]+)\.recruitee\.com", re.I)),
    ("pinpoint", re.compile(r"([A-Za-z0-9_.-]+)\.pinpointhq\.com", re.I)),
]

BAD_SLUGS = {"embed", "api", "v0", "v1", "jobs", "posting-api", "en-us", "en-gb", "apply", "www"}

ROLE_RULES = [
    ("ml_ai", re.compile(r"\b(ai|ml|machine learning|llm|research scientist|research engineer|applied ai|nlp|deep learning|computer vision)\b", re.I)),
    ("security", re.compile(r"\b(security|infosec|appsec|secops|devsecops|trust & safety|penetration)\b", re.I)),
    ("data", re.compile(r"\b(data engineer|analytics engineer|data scientist|bi |business intelligence|etl|data platform)\b", re.I)),
    ("infrastructure", re.compile(r"\b(sre|site reliability|devops|infrastructure|platform engineer|cloud engineer|kubernetes|distributed systems)\b", re.I)),
    ("engineering", re.compile(r"\b(software|backend|frontend|full[- ]?stack|mobile|ios|android|systems|developer|founding engineer|solutions engineer|firmware|robotics|embedded|hardware)\b", re.I)),
    ("product", re.compile(r"\b(product manager|product lead|group pm|head of product|vp of product)\b", re.I)),
    ("design", re.compile(r"\b(designer|ux|ui/ux|design system|creative director)\b", re.I)),
    ("support", re.compile(r"\b(support engineer|technical support|customer support|helpdesk)\b", re.I)),
    ("sales_gtm", re.compile(r"\b(account executive|sdr|bdr|sales|revenue|account manager|customer success|solutions architect|gtm|partnerships)\b", re.I)),
    ("marketing", re.compile(r"\b(marketing|growth|content|brand|communications|devrel|developer advocate|seo)\b", re.I)),
    ("people_talent", re.compile(r"\b(talent|recruiter|recruiting|people partner|human resources|\bhr\b)\b", re.I)),
    ("ops_finance_legal", re.compile(r"\b(finance|accounting|controller|legal|counsel|paralegal|operations|chief of staff|compliance|procurement)\b", re.I)),
]

SKILLS_CI = [
    "Python", "TypeScript", "JavaScript", "Java", "Kotlin", "Swift", "Scala", "Ruby", "PHP", "SQL",
    "React", "Next.js", "Vue", "Node.js", "FastAPI", "Django", "Flask",
    "PostgreSQL", "MySQL", "MongoDB", "Redis", "ClickHouse", "Snowflake", "BigQuery", "DuckDB", "Databricks", "dbt",
    "Kafka", "Airflow", "Kubernetes", "Docker", "Terraform", "AWS", "GCP", "Azure", "Cloudflare", "Linux",
    "PyTorch", "TensorFlow", "JAX", "CUDA", "vLLM", "LangChain", "Hugging Face", "RAG", "LLM", "NLP",
    "Computer Vision", "Generative AI", "AI Agents", "GraphQL", "gRPC", "REST API", "CI/CD", "GitHub Actions",
    "Datadog", "Prometheus", "Grafana", "Figma", "Salesforce", "HubSpot", "Stripe", "SOC 2", "ISO 27001", "HIPAA",
    "ROS2", "SolidWorks", "Verilog", "Embedded Linux", "Distributed Systems", "Observability",
]
SKILLS_CS = ["Go", "R", "C#", "C++", "Rust", "Spark", "Tableau", "Looker"]

_KP_CI = KeywordProcessor(case_sensitive=False)
for _sk in SKILLS_CI:
    _KP_CI.add_keyword(_sk, _sk)
for _alias, _canon in [("Golang", "Go"), ("Postgres", "PostgreSQL"), ("K8s", "Kubernetes"), ("NextJS", "Next.js"), ("NodeJS", "Node.js")]:
    _KP_CI.add_keyword(_alias, _canon)

_KP_CS = KeywordProcessor(case_sensitive=True)
for _sk in SKILLS_CS:
    _KP_CS.add_keyword(_sk, _sk)

EQUITY_RE = re.compile(r"\b(equity|stock options?|rsu|ownership stake|meaningful equity|competitive equity)\b", re.I)


def extract_skills(title: str, desc: str) -> list[str]:
    text = f"{title}\n{desc[:4000]}"
    found = list(dict.fromkeys(_KP_CI.extract_keywords(text) + _KP_CS.extract_keywords(text)))
    return found[:20]


def infer_role_family(title: str, dept: str) -> str:
    txt = f"{title} {dept}"
    for rf, pat in ROLE_RULES:
        if pat.search(txt):
            return rf
    return "other"


def infer_seniority(title: str) -> str:
    t = title.lower()
    if re.search(r"\b(intern|internship|co-op)\b", t):
        return "intern"
    if re.search(r"\b(vp|vice president|chief|cxo|cto|ceo|cfo|cpo|head of|director)\b", t):
        return "executive"
    if re.search(r"\b(founding|staff|principal|distinguished|architect)\b", t):
        return "staff_lead"
    if re.search(r"\b(manager|lead|engineering manager)\b", t):
        return "manager"
    if re.search(r"\b(senior|sr\.?|iii|iv)\b", t):
        return "senior"
    if re.search(r"\b(junior|jr\.?|entry|new grad|associate|i\b)\b", t):
        return "junior"
    return "mid"


def _jobs_match_domain(jobs: list[Any], domain: str, company_name: str) -> bool:
    """Verify at least one job/description/URL references the target startup domain or full name."""
    dom_base = domain.split(".")[0].lower()
    name_low = company_name.lower().strip()
    blob = " ".join(
        f"{j.url} {j.apply_url} {j.company} {(j.description or '')[:1200]}" for j in jobs[:5]
    ).lower()
    if domain.lower() in blob or f"@{domain.lower()}" in blob:
        return True
    if len(name_low) >= 4 and name_low in blob:
        # Ensure it's not a generic 4-letter collision unless domain base also fits
        if len(dom_base) >= 5 or dom_base in blob:
            return True
    return False


async def fetch_board_jobs_safe(ats_type: str, slug: str) -> list[Any]:
    try:
        if not ScraperRegistry.has_scraper(ats_type):
            return []
        scraper = get_scraper(ats_type, slug)
        return await asyncio.wait_for(scraper.afetch(), timeout=25.0)
    except Exception:
        return []


def normalize_ats_jobs(jobs: list[Any], domain: str, ats_type: str, ats_slug: str) -> list[dict[str, Any]]:
    """Zero-LLM deterministic normalization from kalil0321/ats-scrapers Job -> Supabase row."""
    now_iso = datetime.now(timezone.utc).isoformat()
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for j in jobs:
        gid = j.global_id or f"{ats_type}:{ats_slug}:{j.ats_id or j.url}"
        if gid in seen_ids:
            continue
        seen_ids.add(gid)
        desc = (j.description or "").strip()
        title = (j.title or "").strip()
        dept = (j.department or "").strip()
        loc = (j.location or "").strip()
        wtype = str(j.workplace_type or "").lower()
        if not wtype or wtype == "none":
            if j.is_remote:
                wtype = "remote"
            elif "hybrid" in f"{loc} {desc[:400]}".lower():
                wtype = "hybrid"
            elif loc:
                wtype = "onsite"
            else:
                wtype = "unknown"

        skills = extract_skills(title, desc)
        if j.skill_requirements:
            for sr in j.skill_requirements:
                if sr.label and sr.label not in skills:
                    skills.append(sr.label)

        smin = int(j.salary_min) if j.salary_min is not None else None
        smax = int(j.salary_max) if j.salary_max is not None else None
        offers_equity = bool(EQUITY_RE.search(desc[:3000])) or any(
            c.kind == "equity" for c in (j.compensation_components or [])
        )

        hash_input = f"{title}|{dept}|{loc}|{wtype}|{smin}|{smax}|{desc[:2000]}"
        chash = hashlib.sha256(hash_input.encode("utf-8", errors="ignore")).hexdigest()[:24]

        out.append(
            {
                "global_id": gid,
                "startup_domain": domain,
                "ats_type": str(j.ats_type or ats_type),
                "ats_slug": ats_slug,
                "ats_id": str(j.ats_id or ""),
                "url": str(j.url),
                "apply_url": str(j.apply_url or j.url),
                "title": title,
                "department": dept,
                "team": (j.team or "").strip(),
                "role_family": infer_role_family(title, dept),
                "seniority": infer_seniority(title),
                "employment_type": str(j.employment_type or ""),
                "workplace_type": wtype,
                "is_remote": bool(j.is_remote or wtype == "remote"),
                "location_raw": loc,
                "country_iso": (j.country_iso or "").upper(),
                "region": j.region or "",
                "salary_currency": j.salary_currency,
                "salary_period": j.salary_period,
                "salary_min": smin,
                "salary_max": smax,
                "salary_summary": (j.salary_summary or "")[:200],
                "offers_equity": offers_equity,
                "required_skills": skills[:20],
                "description_plain": desc[:15000],
                "raw_json": j.raw if isinstance(j.raw, dict) else {},
                "content_hash": chash,
                "status": "open",
                "missed_runs_count": 0,
                "posted_at": j.posted_at.isoformat() if j.posted_at else None,
                "first_seen_at": now_iso,
                "last_seen_at": now_iso,
                "closed_at": None,
                "updated_at": now_iso,
            }
        )
    return out


async def detect_ats_deterministic(
    toolkit: FreeToolkit,
    domain: str,
    company_name: str,
    careers_urls: list[str],
    homepage_html: str = "",
) -> dict[str, Any]:
    """
    Tier 1: Check homepage/careers URLs directly + get_scraper_for_url() -> confidence 100.
    Tier 2: Check ats_scrapers.find_company() + slug probes with domain verification -> confidence 95 (verified) or 70 (review queue).
    Tier 3: Check if company posts native jobs on its own website -> careers_type='custom_website'.
    """
    # --- Tier 1: Direct URL / Embed Match (Confidence 100) ---
    direct_candidates: list[tuple[str, str, str]] = []
    scan_urls = list(dict.fromkeys(careers_urls + [f"https://{domain}/careers", f"https://{domain}/jobs"]))
    fetched_careers: list[dict[str, Any]] = []

    for prov, pat in ATS_EMBED_PATTERNS:
        for m in pat.finditer(homepage_html):
            sl = m.group(1).strip("/").lower()
            if sl and sl not in BAD_SLUGS and len(sl) >= 2:
                direct_candidates.append((prov, sl, f"homepage_embed:{domain}"))

    for cu in scan_urls[:4]:
        # First check if the URL itself is already an ATS URL
        try:
            scr = get_scraper_for_url(cu)
            jobs = await asyncio.wait_for(scr.afetch(), timeout=20.0)
            if jobs:
                slug_m = re.search(r"/([A-Za-z0-9_.-]+)/?(?:\?|$)", cu)
                sl = slug_m.group(1).lower() if slug_m else domain.split(".")[0]
                return {
                    "status": "verified",
                    "ats_provider": str(scr.ats),
                    "ats_board_slug": sl,
                    "confidence_score": 100,
                    "careers_type": "ats",
                    "careers_url": cu,
                    "evidence": f"direct_ats_url:{cu}",
                    "jobs": jobs,
                }
        except ScraperError:
            pass
        except Exception:
            pass

        page = await toolkit.fetch_site_local(cu)
        if page.get("ok"):
            fetched_careers.append(page)
            blob = page.get("url", "") + "\n" + page.get("raw_html_head", "")
            for prov, pat in ATS_EMBED_PATTERNS:
                for m in pat.finditer(blob):
                    sl = m.group(1).strip("/").lower()
                    if sl and sl not in BAD_SLUGS and len(sl) >= 2:
                        direct_candidates.append((prov, sl, f"careers_page:{page.get('url')}"))

    for prov, sl, ev in dict.fromkeys(direct_candidates):
        jobs = await fetch_board_jobs_safe(prov, sl)
        if jobs:
            return {
                "status": "verified",
                "ats_provider": prov,
                "ats_board_slug": sl,
                "confidence_score": 100,
                "careers_type": "ats",
                "careers_url": ev.split(":", 1)[-1],
                "evidence": ev,
                "jobs": jobs,
            }

    # --- Tier 2: ats_scrapers.find_company() + Controlled Slug Probe ---
    probe_list: list[tuple[str, str, str]] = []
    try:
        df = find_company(company_name)
        if len(df) > 0:
            for _, row in df.head(6).iterrows():
                probe_list.append((str(row["ats"]), str(row["slug"]), f"find_company:{row['url']}"))
    except Exception:
        pass

    dom_base = domain.split(".")[0].lower()
    name_slug = re.sub(r"[^a-z0-9]+", "-", company_name.lower()).strip("-")
    for prov in ("ashby", "greenhouse", "lever", "rippling"):
        for sl in dict.fromkeys([dom_base, name_slug]):
            if sl and len(sl) >= 2:
                probe_list.append((prov, sl, f"slug_probe:{prov}:{sl}"))

    review_candidate: dict[str, Any] | None = None
    for prov, sl, ev in dict.fromkeys(probe_list):
        jobs = await fetch_board_jobs_safe(prov, sl)
        if not jobs:
            continue
        if _jobs_match_domain(jobs, domain, company_name):
            return {
                "status": "verified",
                "ats_provider": prov,
                "ats_board_slug": sl,
                "confidence_score": 95,
                "careers_type": "ats",
                "careers_url": str(jobs[0].url),
                "evidence": f"domain_verified:{ev}",
                "jobs": jobs,
            }
        elif review_candidate is None:
            review_candidate = {
                "startup_domain": domain,
                "candidate_ats": prov,
                "candidate_slug": sl,
                "board_url": str(jobs[0].url),
                "confidence_score": 70,
                "reason": f"Slug matched {prov}:{sl} via {ev}, but job descriptions did not confirm {domain}.",
                "sample_job_titles": [j.title for j in jobs[:5]],
                "status": "pending",
            }

    # --- Tier 3: Custom Website Careers Check (NO HTML job scraping) ---
    for cp in fetched_careers:
        md = (cp.get("markdown") or "").lower()
        if any(k in md for k in ("open positions", "open roles", "current openings", "apply now", "join our team", "view openings")):
            return {
                "status": "custom_website",
                "ats_provider": None,
                "ats_board_slug": None,
                "confidence_score": 0,
                "careers_type": "custom_website",
                "careers_url": cp.get("url", ""),
                "custom_careers_evidence": f"Found native careers page at {cp.get('url')} with open-roles phrasing.",
                "review_candidate": review_candidate,
                "jobs": [],
            }

    return {
        "status": "none",
        "ats_provider": None,
        "ats_board_slug": None,
        "confidence_score": 0,
        "careers_type": "none",
        "careers_url": careers_urls[0] if careers_urls else "",
        "custom_careers_evidence": "",
        "review_candidate": review_candidate,
        "jobs": [],
    }
