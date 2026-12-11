"""ATS Discovery (via kalil0321/ats-scrapers + Strict Domain Proof) & Zero-LLM Clean Job Normalizer (v4)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from ats_scrapers import find_company, get_scraper_for_url
from ats_scrapers.exceptions import ScraperError
from ats_scrapers.scrapers import ScraperRegistry, get_scraper
from flashtext import KeywordProcessor
from rapidfuzz import fuzz

from .tools import FreeToolkit, clean_plain_text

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
TEST_TITLE_RE = re.compile(r"^(?:\[?test\]?(?:\s*[-–:]\s*.*)?|dummy\s+role|sample\s+job)$", re.I)

ROLE_RULES = [
    ("product", re.compile(r"\b(product manager|product lead|group pm|head of product|vp (?:of )?product|product owner|technical pm)\b", re.I)),
    ("ml_ai", re.compile(r"\b(ai engineer|ml engineer|machine learning|research scientist|research engineer|applied ai|nlp|deep learning|computer vision|ai researcher|robot learning)\b", re.I)),
    ("security", re.compile(r"\b(security|infosec|appsec|secops|devsecops|trust & safety|penetration)\b", re.I)),
    ("data", re.compile(r"\b(data engineer|analytics engineer|data scientist|business intelligence|etl|data platform)\b", re.I)),
    ("infrastructure", re.compile(r"\b(sre|site reliability|devops|infrastructure|platform engineer|cloud engineer|kubernetes|distributed systems)\b", re.I)),
    ("engineering", re.compile(r"\b(software|backend|frontend|full[- ]?stack|mobile|ios|android|systems|developer|founding engineer|product engineer|engineering manager|engineering lead|mechanical engineer|electrical engineer|aerospace engineer|solutions engineer|firmware|robotics|embedded|hardware|object storage)\b", re.I)),
    ("design", re.compile(r"\b(designer|ux|ui/ux|design system|creative director|head of design|product design)\b", re.I)),
    ("support", re.compile(r"\b(support engineer|technical support|customer support|helpdesk)\b", re.I)),
    ("sales_gtm", re.compile(r"\b(account executive|sdr|bdr|sales|business development|revenue|account manager|customer success|solutions? architect|gtm|partnerships|ecosystem)\b", re.I)),
    ("marketing", re.compile(r"\b(marketing|growth|community lead|community manager|content|brand|communications|devrel|developer advocate|seo)\b", re.I)),
    ("people_talent", re.compile(r"\b(talent|recruiter|recruiting|people partner|human resources|\bhr\b)\b", re.I)),
    ("ops_finance_legal", re.compile(r"\b(finance|accounting|controller|legal|counsel|paralegal|operations|chief of staff|compliance|procurement)\b", re.I)),
    ("engineering", re.compile(r"\bengineer(?:ing)?\b", re.I)),
]

SKILLS_CI = [
    "Python", "TypeScript", "JavaScript", "Java", "Kotlin", "Swift", "Scala", "Ruby", "PHP", "SQL",
    "React", "Next.js", "Vue", "Angular", "Node.js", "FastAPI", "Django", "Flask",
    "PostgreSQL", "MySQL", "MongoDB", "Redis", "ClickHouse", "Snowflake", "BigQuery", "DuckDB", "Databricks", "dbt",
    "Kafka", "Airflow", "Kubernetes", "Docker", "Terraform", "AWS", "GCP", "Azure", "Cloudflare", "Linux",
    "PyTorch", "TensorFlow", "JAX", "CUDA", "vLLM", "LangChain", "Hugging Face", "RAG", "LLM", "NLP",
    "Computer Vision", "Generative AI", "AI Agents", "GraphQL", "gRPC", "REST API", "CI/CD", "GitHub Actions",
    "Datadog", "Prometheus", "Grafana", "Figma", "Salesforce", "HubSpot", "Stripe", "SOC 2", "ISO 27001", "HIPAA",
    "ROS2", "SolidWorks", "Verilog", "Embedded Linux", "Distributed Systems", "Observability",
]
SKILLS_CS = ["C#", "C++", "Rust", "Spark", "Tableau", "Looker"]

_KP_CI = KeywordProcessor(case_sensitive=False)
for _sk in SKILLS_CI:
    _KP_CI.add_keyword(_sk, _sk)
for _alias, _canon in [("Golang", "Go"), ("Postgres", "PostgreSQL"), ("K8s", "Kubernetes"), ("NextJS", "Next.js"), ("NodeJS", "Node.js"), ("RStudio", "R")]:
    _KP_CI.add_keyword(_alias, _canon)

_KP_CS = KeywordProcessor(case_sensitive=True)
for _sk in SKILLS_CS:
    _KP_CS.add_keyword(_sk, _sk)

_GO_LANG_RE = re.compile(r"\bGo(?:lang)?(?:/[A-Za-z+#]+|\s+(?:programming|language|services?|microservices?|backend))|\b(?:Python|Rust|TypeScript|Java)/Go\b")
_R_LANG_RE = re.compile(r"\bR\s+(?:programming|language)\b|\b(?:Python|SQL)/R\b")

EQUITY_RE = re.compile(r"\b(equity|stock options?|rsu|ownership stake|meaningful equity|competitive equity)\b", re.I)
SALARY_TEXT_RE = re.compile(
    r"(\$|€|£|USD|EUR|GBP|CAD)\s?(\d{2,3}(?:,\d{3})|\d{2,3}k)\s*(?:USD|EUR|GBP|CAD)?\s*(?:(?:[-–—]|to|and)\s*(?:\$|€|£|USD|EUR|GBP|CAD)?\s?(\d{2,3}(?:,\d{3})|\d{2,3}k)\s*(?:USD|EUR|GBP|CAD)?)?",
    re.I,
)


def _parse_money(tok: str | None) -> int | None:
    if not tok:
        return None
    t = tok.lower().replace(",", "").strip()
    mult = 1000 if t.endswith("k") else 1
    try:
        v = int(float(t.rstrip("k")) * mult)
        return v if v >= 15000 else None
    except Exception:
        return None


def extract_salary_from_text(desc: str) -> tuple[int | None, int | None, str | None, str]:
    m = SALARY_TEXT_RE.search((desc or "")[:5000])
    if not m:
        return None, None, None, ""
    cur_raw = (m.group(1) or "$").upper()
    cur = {"$": "USD", "€": "EUR", "£": "GBP"}.get(cur_raw, cur_raw)
    lo = _parse_money(m.group(2))
    hi = _parse_money(m.group(3)) or lo
    if lo is None:
        return None, None, None, ""
    return lo, hi, cur, m.group(0)[:120]


def infer_country_from_location(loc: str) -> str:
    l = (loc or "").lower()
    if not l:
        return ""
    if re.search(r"\b(canada|toronto|vancouver|montreal|ottawa|waterloo|calgary|ontario|quebec|british columbia)\b", l) or re.search(r",\s*(on|bc|qc|ab)\b", l):
        return "CA"
    if re.search(r"\b(united states|usa|u\.s\.|san francisco|new york|nyc|seattle|austin|boston|los angeles|chicago|denver|atlanta|california|texas|massachusetts|washington)\b", l) or re.search(r",\s*(ca|ny|tx|wa|ma|il|co|fl|ga|nc|va|pa|oh|mi|az|or|ut|nj|mn|md|tn)\b", l):
        return "US"
    if re.search(r"\b(united kingdom|uk|london|manchester|edinburgh|england|scotland)\b", l):
        return "GB"
    if re.search(r"\b(germany|berlin|munich|hamburg|frankfurt)\b", l):
        return "DE"
    if re.search(r"\b(france|paris|lyon)\b", l):
        return "FR"
    if re.search(r"\b(india|bangalore|bengaluru|mumbai|delhi|hyderabad|pune)\b", l):
        return "IN"
    if re.search(r"\b(singapore|australia|sydney|melbourne|ireland|dublin|netherlands|amsterdam|spain|madrid|barcelona|sweden|stockholm|poland|warsaw|brazil|mexico|japan|tokyo)\b", l):
        for code, pat in [("SG", "singapore"), ("AU", "australia|sydney|melbourne"), ("IE", "ireland|dublin"), ("NL", "netherlands|amsterdam"), ("ES", "spain|madrid|barcelona"), ("SE", "sweden|stockholm"), ("PL", "poland|warsaw"), ("BR", "brazil"), ("MX", "mexico"), ("JP", "japan|tokyo")]:
            if re.search(pat, l):
                return code
    if re.search(r"\b(ca|ny|tx|wa|ma|il|co)\b", l):
        return "US"
    return ""


def extract_skills(title: str, desc_plain: str) -> list[str]:
    text = f"{title}\n{desc_plain[:4000]}"
    found = list(dict.fromkeys(_KP_CI.extract_keywords(text) + _KP_CS.extract_keywords(text)))
    if "Go" not in found and _GO_LANG_RE.search(text):
        found.append("Go")
    if "R" not in found and _R_LANG_RE.search(text):
        found.append("R")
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
    if re.search(r"\b(founding|staff|principal|distinguished|architect|tech lead|team lead)\b", t):
        return "staff_lead"
    if re.search(r"\b(manager|lead|engineering manager)\b", t):
        return "manager"
    if re.search(r"\b(senior|sr\.?|iii|iv)\b", t):
        return "senior"
    if re.search(r"\b(junior|jr\.?|entry|new grad|associate|i\b)\b", t):
        return "junior"
    return "mid"


def _jobs_match_domain(jobs: list[Any], domain: str, company_name: str) -> bool:
    """Strict domain proof: rejects collisions like tryrender.ai->render.com and origin.bio->origin.bamboohr.com."""
    dom_low = domain.lower().strip()
    dom_base = dom_low.split(".")[0]
    name_low = re.sub(r"\s+", " ", company_name.lower().strip())
    # Exclude ATS board URL host/slug when testing job text so slug itself never self-proves ownership
    text_blob = " ".join(
        f"{j.company} {clean_plain_text((j.description or '')[:2000])}" for j in jobs[:6]
    ).lower()
    url_blob = " ".join(f"{j.url} {j.apply_url}" for j in jobs[:6]).lower()
    full_blob = f"{url_blob} {text_blob}"

    if dom_low in full_blob or f"@{dom_low}" in full_blob:
        return True

    # Check if job text explicitly claims a DIFFERENT company website/email domain
    alt_domains = set(re.findall(r"@([a-z0-9.-]+\.[a-z]{2,})", full_blob))
    for alt in alt_domains:
        if alt != dom_low and dom_base not in alt and not alt.endswith(("ashbyhq.com", "greenhouse.io", "lever.co", "bamboohr.com", "gmail.com")):
            return False

    name_clean = re.sub(r"[^a-z0-9]", "", name_low)
    core_name = re.sub(r"\s+(?:ai|io|hq|inc|llc|labs|tech|co|app)\.?$", "", name_low).strip()
    core_clean = re.sub(r"[^a-z0-9]", "", core_name)
    name_hits = len(re.findall(rf"\b{re.escape(core_name or name_low)}\b", text_blob)) if (core_name or name_low) else 0
    comp_match = any(
        fuzz.token_sort_ratio(name_low, (j.company or "").lower()) >= 90
        or (name_clean and re.sub(r"[^a-z0-9]", "", (j.company or "").lower()) == name_clean)
        for j in jobs[:5]
    )

    if (
        len(dom_base) >= 9
        and core_clean
        and len(core_clean) >= 5
        and (dom_base.startswith(core_clean) or dom_base.endswith(core_clean))
        and any(dom_base in str(j.url).lower() for j in jobs[:5])
        and name_hits >= 1
    ):
        return True

    if (
        len(name_low.split()) >= 2
        and len(dom_base) >= 8
        and dom_base == name_clean
        and comp_match
        and (name_hits >= 1 or bool(re.search(rf"\b{re.escape(name_low)}\b", text_blob)))
    ):
        return True

    if len(dom_base) <= 7 or (dom_base != name_clean and dom_base != core_clean):
        return False

    if len(dom_base) == 8:
        return name_hits >= 2 and comp_match

    return name_hits >= 1 and comp_match


@dataclass
class FetchResult:
    ok: bool
    jobs: list[Any] = field(default_factory=list)
    error: str = ""


async def fetch_board_jobs_result(ats_type: str, slug: str) -> FetchResult:
    try:
        if not ScraperRegistry.has_scraper(ats_type):
            return FetchResult(ok=False, error=f"unsupported_ats:{ats_type}")
        scraper = get_scraper(ats_type, slug)
        jobs = await asyncio.wait_for(scraper.afetch(), timeout=12.0)
        return FetchResult(ok=True, jobs=list(jobs or []))
    except Exception as exc:
        return FetchResult(ok=False, error=f"{type(exc).__name__}: {str(exc)[:140]}")


async def fetch_board_jobs_safe(ats_type: str, slug: str) -> list[Any]:
    res = await fetch_board_jobs_result(ats_type, slug)
    return res.jobs


def normalize_ats_jobs(jobs: list[Any], domain: str, ats_type: str, ats_slug: str) -> list[dict[str, Any]]:
    """Zero-LLM deterministic normalization from kalil0321/ats-scrapers Job -> clean Supabase row."""
    now_iso = datetime.now(timezone.utc).isoformat()
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for j in jobs:
        title = (j.title or "").strip()
        if not title or TEST_TITLE_RE.match(title):
            continue
        gid = j.global_id or f"{ats_type}:{ats_slug}:{j.ats_id or j.url}"
        if gid in seen_ids:
            continue
        seen_ids.add(gid)

        desc_plain = clean_plain_text(j.description or "")
        dept = (j.department or "").strip()
        loc = (j.location or "").strip()
        wtype = str(j.workplace_type or "").lower()
        if not wtype or wtype == "none":
            if j.is_remote:
                wtype = "remote"
            elif "hybrid" in f"{loc} {desc_plain[:400]}".lower():
                wtype = "hybrid"
            elif loc:
                wtype = "onsite"
            else:
                wtype = "unknown"

        skills = extract_skills(title, desc_plain)
        if j.skill_requirements:
            for sr in j.skill_requirements:
                if sr.label and sr.label not in skills:
                    skills.append(sr.label)

        smin = int(j.salary_min) if j.salary_min is not None else None
        smax = int(j.salary_max) if j.salary_max is not None else None
        scur = j.salary_currency
        sper = j.salary_period
        ssum = (j.salary_summary or "")[:200]
        # Filter bogus test numbers like "1" or "10" from BambooHR
        if smin is not None and smin < 1000 and str(sper or "").upper() != "HOUR":
            smin = smax = scur = sper = None
            ssum = ""
        if smin is None and smax is None:
            rlo, rhi, rcur, rsum = extract_salary_from_text(desc_plain)
            if rlo is not None:
                smin, smax, scur, sper, ssum = rlo, rhi, rcur, "YEAR", rsum

        country_iso = (j.country_iso or "").upper() or infer_country_from_location(loc)
        offers_equity = bool(EQUITY_RE.search(desc_plain[:3000])) or any(
            c.kind == "equity" for c in (j.compensation_components or [])
        )

        hash_input = f"{title}|{dept}|{loc}|{wtype}|{smin}|{smax}|{desc_plain[:2000]}"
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
                "country_iso": country_iso,
                "region": j.region or "",
                "salary_currency": scur,
                "salary_period": sper,
                "salary_min": smin,
                "salary_max": smax,
                "salary_summary": ssum,
                "offers_equity": offers_equity,
                "required_skills": skills[:20],
                "description_plain": desc_plain[:15000],
                "data_sources": [f"ats_scrapers:{ats_type}"],
                "content_hash": chash,
                "status": "open",
                "missed_runs_count": 0,
                "posted_at": j.posted_at.isoformat() if j.posted_at else None,
                "first_seen_at": now_iso,
                "last_seen_at": now_iso,
                "last_verified_at": now_iso,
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
    skip_path_probes: bool = False,
) -> dict[str, Any]:
    """
    Tier 1: Check homepage/careers URLs directly + get_scraper_for_url() -> confidence 100.
    Tier 2: Check ats_scrapers.find_company() (strict fuzz>=88) + slug probes with strict domain proof.
    Tier 3: Check if company posts native jobs on its own website -> careers_type='custom_website'.
    """
    direct_candidates: list[tuple[str, str, str]] = []
    scan_urls = [] if skip_path_probes else list(
        dict.fromkeys(
            careers_urls
            + [
                f"https://{domain}/careers",
                f"https://{domain}/jobs",
                f"https://{domain}/recruitment",
            ]
        )
    )
    fetched_careers: list[dict[str, Any]] = []
    extra_emails: list[str] = []

    for prov, pat in ATS_EMBED_PATTERNS:
        for m in pat.finditer(homepage_html):
            sl = m.group(1).strip("/").lower()
            if sl and sl not in BAD_SLUGS and len(sl) >= 2:
                direct_candidates.append((prov, sl, f"homepage_embed:{domain}"))

    non_ats_urls: list[str] = []
    for cu in scan_urls[:6]:
        try:
            scr = get_scraper_for_url(cu)
            jobs = await asyncio.wait_for(scr.afetch(), timeout=12.0)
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
                    "emails": extra_emails,
                }
        except ScraperError:
            non_ats_urls.append(cu)
        except Exception:
            non_ats_urls.append(cu)

    if non_ats_urls:
        pages = await asyncio.gather(*(toolkit.fetch_site_local(cu) for cu in non_ats_urls))
        for page in pages:
            if page.get("ok"):
                fetched_careers.append(page)
                for em in page.get("emails") or []:
                    if em not in extra_emails:
                        extra_emails.append(em)
                blob = page.get("url", "") + "\n" + page.get("raw_html_head", "")
                for prov, pat in ATS_EMBED_PATTERNS:
                    for m in pat.finditer(blob):
                        sl = m.group(1).strip("/").lower()
                        if sl and sl not in BAD_SLUGS and len(sl) >= 2:
                            direct_candidates.append((prov, sl, f"careers_page:{page.get('url')}"))

    unique_direct = list(dict.fromkeys(direct_candidates))
    if unique_direct:
        direct_results = await asyncio.gather(*(fetch_board_jobs_safe(prov, sl) for prov, sl, _ in unique_direct))
        for (prov, sl, ev), jobs in zip(unique_direct, direct_results):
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
                    "emails": extra_emails,
                }

    # --- Tier 2: Strict find_company() + Controlled Slug Probe (parallelized) ---
    probe_list: list[tuple[str, str, str]] = []
    try:
        df = find_company(company_name)
        if len(df) > 0:
            for _, row in df.head(6).iterrows():
                cand_name = str(row.get("name") or "")
                if fuzz.token_sort_ratio(company_name.lower(), cand_name.lower()) >= 88:
                    probe_list.append((str(row["ats"]), str(row["slug"]), f"find_company:{row['url']}"))
    except Exception:
        pass

    dom_base = domain.split(".")[0].lower()
    name_slug = re.sub(r"[^a-z0-9]+", "-", company_name.lower()).strip("-")
    for prov in ("ashby", "greenhouse", "lever", "rippling"):
        for sl in dict.fromkeys([dom_base, name_slug]):
            if sl and len(sl) >= 2:
                probe_list.append((prov, sl, f"slug_probe:{prov}:{sl}"))

    # Deduplicate by (prov, sl) so we don't fetch same board twice
    dedup_probes: list[tuple[str, str, str]] = []
    seen_ps: set[tuple[str, str]] = set()
    for prov, sl, ev in probe_list:
        key = (prov.lower(), sl.lower())
        if key not in seen_ps:
            seen_ps.add(key)
            dedup_probes.append((prov, sl, ev))

    review_candidate: dict[str, Any] | None = None
    probe_results = await asyncio.gather(*(fetch_board_jobs_safe(prov, sl) for prov, sl, _ in dedup_probes))
    for (prov, sl, ev), jobs in zip(dedup_probes, probe_results):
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
                "emails": extra_emails,
            }
        elif review_candidate is None:
            review_candidate = {
                "startup_domain": domain,
                "candidate_ats": prov,
                "candidate_slug": sl,
                "board_url": str(jobs[0].url),
                "confidence_score": 70,
                "reason": f"Candidate {prov}:{sl} via {ev}, but jobs did not prove ownership of {domain}.",
                "sample_job_titles": [j.title for j in jobs[:5]],
                "status": "pending",
            }

    # --- Tier 3: Custom Website Careers Check & External Job Boards (e.g. Dover) ---
    ext_candidates = list(scan_urls) + [cp.get("url", "") for cp in fetched_careers]
    for cu in ext_candidates:
        cul = cu.lower()
        if any(ext in cul for ext in ("jobs.dover.com/", "app.dover.com/jobs/", "workatastartup.com/")):
            return {
                "status": "custom_website",
                "ats_provider": None,
                "ats_board_slug": None,
                "confidence_score": 0,
                "careers_type": "custom_website",
                "careers_url": cu.split("?")[0],
                "custom_careers_evidence": f"Found external job board at {cu.split('?')[0]} (unsupported by ats-scrapers).",
                "review_candidate": review_candidate,
                "jobs": [],
                "emails": extra_emails,
            }

    def _not_social_or_yc(u: str) -> bool:
        ul = (u or "").lower()
        return (
            bool(u)
            and not any(b in ul for b in ("ycombinator.com", "linkedin.com", "x.com", "twitter.com", "github.com"))
            and not re.search(r"/(?:recruiterfaq|recruiters?|faq|privacy|terms|pricing|login|signup)(?:/|$)", ul)
        )

    for cp in fetched_careers:
        raw_cu = cp.get("url", "")
        cu = raw_cu.lower()
        md = (cp.get("markdown") or "").lower()
        if _not_social_or_yc(raw_cu) and any(p in cu for p in ("/career", "/jobs", "/hiring", "/recruit", "recruitment", "jobs.", "careers.")) and any(
            k in md
            for k in (
                "open positions", "open roles", "current openings", "apply now",
                "join our team", "view openings", "submit your application", "we are hiring",
            )
        ):
            return {
                "status": "custom_website",
                "ats_provider": None,
                "ats_board_slug": None,
                "confidence_score": 0,
                "careers_type": "custom_website",
                "careers_url": raw_cu,
                "custom_careers_evidence": f"Found native careers page at {raw_cu} with open-roles phrasing.",
                "review_candidate": review_candidate,
                "jobs": [],
                "emails": extra_emails,
            }

    return {
        "status": "none",
        "ats_provider": None,
        "ats_board_slug": None,
        "confidence_score": 0,
        "careers_type": "none",
        "careers_url": next(
            (cp.get("url", "") for cp in fetched_careers if _not_social_or_yc(cp.get("url", "")) and any(k in (cp.get("url") or "").lower() for k in ("/career", "/jobs", "/hiring", "/recruit"))),
            "",
        ),
        "custom_careers_evidence": "",
        "review_candidate": review_candidate,
        "has_careers_signal": bool(careers_urls or fetched_careers or review_candidate),
        "jobs": [],
        "emails": extra_emails,
    }
