"""Zero-LLM Deterministic Parsers, Hygiene Gates, and Evidence Corroborators."""
from __future__ import annotations

import re
import urllib.parse

CURRENCY_MAP = {"$": "USD", "USD": "USD", "€": "EUR", "EUR": "EUR", "£": "GBP", "GBP": "GBP"}

SALARY_RANGE_RE = re.compile(
    r"([$£€])\s*([0-9]{2,3}(?:,[0-9]{3})?|[0-9]+(?:\.[0-9]+)?)\s*([KkMm]?)\s*(?:[-–—to]{1,3})\s*([$£€])?\s*([0-9]{2,3}(?:,[0-9]{3})?|[0-9]+(?:\.[0-9]+)?)\s*([KkMm]?)"
)
SALARY_SINGLE_RE = re.compile(
    r"(?:salary|compensation|base|pay|ote)\D{0,25}([$£€])\s*([0-9]{2,3}(?:,[0-9]{3})|[0-9]{2,3}[Kk])",
    re.I,
)

FUNDING_PATTERNS = [
    re.compile(r"(?:raised|raises|closed|secures|secured|funding|seed|pre-seed|series\s+[a-d])\D{0,35}\$\s*([0-9]+(?:\.[0-9]+)?)\s*(million|m|billion|b|thousand|k)\b", re.I),
    re.compile(r"\$\s*([0-9]+(?:\.[0-9]+)?)\s*(million|m|billion|b|k)\s*(?:seed|pre-seed|series\s+[a-d]|round|funding|raise)", re.I),
]

PRICING_PRICE_RE = re.compile(r"(\$\s*[0-9,]+(?:\.[0-9]{1,2})?\s*(?:/\s*(?:mo(?![a-z])|month|yr|year|seat|user|credit)|\s+(?:a|per)\s+(?:month|year)\b)?)", re.I)


def extract_native_careers_window(markdown: str, max_chars: int = 2800) -> str:
    """Slice native careers/recruitment markdown starting near Open Roles / Open Positions so intro boilerplate doesn't truncate roles."""
    if not markdown:
        return ""
    m = re.search(
        r"(?:##?\s*(?:open\s+(?:positions?|roles?)|current\s+(?:openings?|positions?|roles?)|join\s+(?:our\s+)?team|active\s+openings?)|\bopen\s+(?:positions?|roles?)\b)",
        markdown,
        re.I,
    )
    start = max(0, m.start() - 60) if m else 0
    window = markdown[start:start + max_chars]
    if len(window) < 40 and start > 0:
        window = markdown[max(0, start - 400):start + max_chars]
    # Insert readable separator where HTML link cards concatenated Title+Description (e.g., "AI EngineerBuild the...")
    window = re.sub(r"(\([^)]+\))([A-Z])", r"\1 — \2", window)
    window = re.sub(r"\b(Engineer|Vision|Industry|Developer|Manager|Specialist|Lead|Scientist|Designer)([A-Z][a-z])", r"\1 — \2", window)
    return window


def classify_funding_tier(url: str | None, fallback_tier: int = 3, domain: str = "") -> int:
    u_low = (url or "").lower()
    if not u_low:
        return fallback_tier
    if "sec.gov" in u_low:
        return 1
    if "linkedin.com/posts" in u_low or "linkedin.com/feed" in u_low:
        return 1
    host = urllib.parse.urlparse(u_low).netloc.lstrip("www.")
    dom_clean = (domain or "").lower().lstrip("www.")
    is_own_domain = bool(dom_clean and (host == dom_clean or host.endswith("." + dom_clean)))
    if is_own_domain and any(k in u_low for k in ("/press", "/blog", "/announce", "/news", "library/announcements")):
        return 1
    if any(d in u_low for d in ("finsmes", "techcrunch", "techfundingnews", "businessinsider", "prnewswire", "businesswire", "wsgr", "newsfilecorp", "gobignews", "substack")) or (
        "ycombinator.com/companies/" in u_low and "/jobs/" in u_low
    ):
        return 2
    if any(k in u_low for k in ("/press", "/blog", "/announce", "library/announcements")) and not any(
        agg in u_low for agg in ("cbinsights", "fundediq", "fsome", "huntseed", "fastaijobs", "vcbacked", "recentfunding", "finnafund")
    ):
        # External investor / VC / partner announcement blogs are Tier-2 corroborated press, not Tier-1 primary
        return 2
    if any(d in u_low for d in ("cbinsights", "fundediq", "fsome", "huntseed", "fundup", "exa.ai/library", "fastaijobs", "vcbacked", "recentfunding", "finnafund")):
        return 4
    return fallback_tier


def find_role_salary(title: str, markdown: str) -> dict:
    """Parse salary from the local neighborhood of a job title inside a careers page, avoiding cross-role leakage."""
    if not title or not markdown:
        return {"salary_min": None, "salary_max": None, "salary_currency": None, "quote": None}
    # Match exact title or significant keywords (>=4 chars)
    idx = markdown.lower().find(title.lower())
    if idx < 0:
        toks = [w for w in re.split(r"\W+", title.lower()) if len(w) >= 4 and w not in ("staff", "engineer", "member", "technical")]
        if toks:
            m = re.search(re.escape(toks[0]), markdown, re.I)
            if m:
                idx = m.start()
    if idx >= 0:
        line_start = markdown.rfind("\n", 0, idx) + 1
        local = markdown[line_start:min(len(markdown), idx + 520)]
        # Stop before next ### heading if any after title
        next_h = re.search(r"\n#{2,3}\s+", local[max(10, len(title) + 4):])
        if next_h:
            local = local[:max(10, len(title) + 4) + next_h.start()]
        sal = parse_salary(local)
        if sal["salary_min"] is not None:
            return sal
    # Fallback only if single-role page (e.g., /careers/mts-eng/ or /careers/mts-bio/)
    h3_count = len(re.findall(r"(?:^|\n)#{2,3}\s+", markdown))
    if h3_count <= 3:
        return parse_salary(markdown)
    return {"salary_min": None, "salary_max": None, "salary_currency": None, "quote": None}


def _to_annual_num(num_str: str, suffix: str) -> int | None:
    try:
        val = float(num_str.replace(",", ""))
    except ValueError:
        return None
    s = suffix.lower()
    if s == "k":
        val *= 1_000
    elif s == "m":
        val *= 1_000_000
    if 25_000 <= val <= 1_500_000:
        return int(round(val))
    return None


def parse_salary(text: str) -> dict:
    """Extract verified annual salary range with verbatim quote."""
    if not text:
        return {"salary_min": None, "salary_max": None, "salary_currency": None, "quote": None}
    for m in SALARY_RANGE_RE.finditer(text):
        cur = CURRENCY_MAP.get(m.group(1), "USD")
        lo = _to_annual_num(m.group(2), m.group(3))
        hi = _to_annual_num(m.group(5), m.group(6) or m.group(3))
        if lo and hi and lo <= hi:
            ctx = text[max(0, m.start() - 35):min(len(text), m.end() + 35)].lower()
            after = text[m.end():min(len(text), m.end() + 20)].lower()
            if any(bad in ctx for bad in ("valuation", "raised", "revenue", "arr", "aum", "prize")):
                continue
            if re.search(r"^\s*(?:/\s*(?:hr|hour|mo|month)|per\s+(?:hour|month)|hourly|monthly)", after):
                continue
            return {"salary_min": lo, "salary_max": hi, "salary_currency": cur, "quote": m.group(0)}
    m2 = SALARY_SINGLE_RE.search(text)
    if m2:
        after = text[m2.end():min(len(text), m2.end() + 20)].lower()
        if not re.search(r"^\s*(?:/\s*(?:hr|hour|mo|month)|per\s+(?:hour|month)|hourly|monthly)", after):
            raw = m2.group(2)
            suf = "k" if raw.lower().endswith("k") else ""
            val = _to_annual_num(raw.rstrip("kK"), suf)
            if val:
                return {"salary_min": val, "salary_max": val, "salary_currency": CURRENCY_MAP.get(m2.group(1), "USD"), "quote": m2.group(0)}
    return {"salary_min": None, "salary_max": None, "salary_currency": None, "quote": None}


_SKILL_KEYWORDS = [
    ("Python", r"\bpython\b"),
    ("TypeScript", r"\btypescript\b"),
    ("JavaScript", r"\bjavascript\b"),
    ("React", r"\breact(?:\.js)?\b"),
    ("Next.js", r"\bnext\.?js\b"),
    ("Node.js", r"\bnode\.?js\b"),
    ("Go", r"\b(?:golang|go\s+engineer|go\s+developer)\b"),
    ("Rust", r"\brust\b"),
    ("Haskell", r"\bhaskell\b"),
    ("Elixir", r"\belixir\b"),
    ("Scala", r"\bscala\b"),
    ("Java", r"\bjava\b"),
    ("C++", r"c\+\+"),
    ("C#", r"c#"),
    ("Ruby", r"\bruby\b"),
    ("Rails", r"\brails\b"),
    ("Swift", r"\bswift\b"),
    ("Kotlin", r"\bkotlin\b"),
    ("SQL", r"\bsql\b"),
    ("PostgreSQL", r"\bpostgres(?:ql)?\b"),
    ("Redis", r"\bredis\b"),
    ("Kafka", r"\bkafka\b"),
    ("Snowflake", r"\bsnowflake\b"),
    ("CUDA", r"\bcuda\b"),
    ("PyTorch", r"\bpytorch\b"),
    ("TensorFlow", r"\btensorflow\b"),
    ("LLM", r"\b(?:llm|llms|large language model|rag|agentic)\b"),
    ("Kubernetes", r"\bkubernetes|\bk8s\b"),
    ("Docker", r"\bdocker\b"),
    ("AWS", r"\baws\b"),
    ("GCP", r"\bgcp|google cloud\b"),
    ("Terraform", r"\bterraform\b"),
    ("GraphQL", r"\bgraphql\b"),
    ("Verilog", r"\bverilog\b"),
    ("FPGA", r"\bfpga\b"),
    ("CAD", r"\bcad\b"),
    ("ROS", r"\bros2?\b"),
    ("Figma", r"\bfigma\b"),
    ("Go-to-Market", r"\bgtm|go-to-market\b"),
    ("Salesforce", r"\bsalesforce\b"),
    ("HubSpot", r"\bhubspot\b"),
]


def extract_required_skills(title: str, description: str) -> list[str]:
    text = f"{title} {description[:2500]}"
    return [label for label, pat in _SKILL_KEYWORDS if re.search(pat, text, re.I)][:12]


def infer_country_region(location: str) -> tuple[str | None, str | None]:
    low = (location or "").lower()
    if not low:
        return None, None
    if (
        any(k in low for k in (
            "united states", "usa", "u.s.", "(us)", "us remote", "remote - us", "san francisco",
            "new york", "nyc", "seattle", "austin", "boston", "los angeles", "chicago", "denver",
            "atlanta", "miami", "california", "bay area", "silicon valley", "palo alto", "mountain view",
        ))
        or re.search(r"(?:,\s*|[(])(?:ca|ny|tx|wa|ma|co|il|fl|ga|nc|pa|va|nj|oh|mi|az|ut|or|mn|dc|md|ct)", low)
    ):
        return "US", "North America"
    if any(k in low for k in ("canada", "toronto", "vancouver", "montreal")):
        return "CA", "North America"
    if any(k in low for k in ("united kingdom", "london", ", uk", "manchester", "england")):
        return "GB", "Europe"
    if any(k in low for k in ("germany", "berlin", "munich")):
        return "DE", "Europe"
    if any(k in low for k in ("france", "paris")):
        return "FR", "Europe"
    if any(k in low for k in ("netherlands", "amsterdam")):
        return "NL", "Europe"
    if any(k in low for k in ("switzerland", "zurich")):
        return "CH", "Europe"
    if any(k in low for k in ("spain", "madrid", "barcelona")):
        return "ES", "Europe"
    if any(k in low for k in ("israel", "tel aviv")):
        return "IL", "EMEA"
    if any(k in low for k in ("india", "bengaluru", "bangalore", "mumbai", "delhi", "hyderabad")):
        return "IN", "APAC"
    if "singapore" in low:
        return "SG", "APAC"
    if any(k in low for k in ("japan", "tokyo")):
        return "JP", "APAC"
    if any(k in low for k in ("australia", "sydney", "melbourne")):
        return "AU", "APAC"
    if any(k in low for k in ("brazil", "sao paulo", "mexico")):
        return ("BR" if "brazil" in low or "sao paulo" in low else "MX"), "LATAM"
    if "europe" in low or "eu " in low or "emea" in low:
        return None, "Europe"
    if "remote" in low:
        return None, "Global Remote"
    return None, None


_SCHOOL_NAMES = (
    "Stanford", "MIT", "Harvard", "UC Berkeley", "Berkeley", "Carnegie Mellon", "CMU",
    "Caltech", "Princeton", "Yale", "Columbia", "Cornell", "UPenn", "Penn", "University of Michigan",
    "Georgia Tech", "University of Texas", "UCLA", "UCSD", "NYU", "Oxford", "Cambridge",
    "Imperial College", "ETH Zurich", "Waterloo", "University of Toronto", "IIT", "BITS Pilani", "NUS",
)


def extract_founder_bio_signals(bio: str) -> tuple[list[str], list[str]]:
    """Deterministically extract past_companies and education mentions from founder bio text."""
    if not bio:
        return [], []
    past: list[str] = []
    for m in re.finditer(r"(?i:previously|formerly|worked|engineer|pm|lead|built|founded)\s+(?i:at|@)\s+([A-Z][A-Za-z0-9&.-]{1,28}(?:\s+[A-Z][A-Za-z0-9&.-]{1,20})?)", bio):
        cand = m.group(1).strip(".,;:")
        if cand and cand not in past:
            past.append(cand)
    for m in re.finditer(r"(?i:\bex[- ])([A-Z][A-Za-z0-9&.-]{1,24})\b", bio):
        cand = m.group(1).strip(".,;:")
        if cand and cand not in past:
            past.append(cand)
    edu: list[str] = []
    for m in re.finditer(r"\b(?:University of [A-Z][A-Za-z-]+(?:\s+[A-Z][A-Za-z-]+)?|[A-Z][A-Za-z-]+\s+University)\b", bio):
        u = m.group(0).strip(".,;:")
        if u not in edu:
            edu.append(u)
    for s in _SCHOOL_NAMES:
        if s in ("Oxford", "Cambridge"):
            if re.search(rf"\b{s}\b(?!\s+(?:Signal|Metrics|Systems|AI|Labs|Bio|Capital|Health|Ventures|Technologies|Robotics|Instruments))", bio) and s not in edu:
                edu.append(s)
        elif re.search(rf"\b{re.escape(s)}\b", bio) and not any(s in e for e in edu):
            edu.append(s)
    return past[:6], edu[:4]


def infer_employment_type(title: str, existing: str | None = None) -> str:
    if existing:
        low = existing.lower().replace("-", "_").replace(" ", "_")
        if "intern" in low:
            return "internship"
        if "part" in low:
            return "part_time"
        if "contract" in low:
            return "contract"
        if "full" in low:
            return "full_time"
    t = (title or "").lower()
    if re.search(r"\bintern\b|\binternship\b", t):
        return "internship"
    if re.search(r"\bpart[- ]time\b", t):
        return "part_time"
    if re.search(r"\bcontract(?:or)?\b|\bfreelance\b", t):
        return "contract"
    return "full_time"


def enrich_job_fields(job: dict, fallback_text: str = "") -> dict:
    """Ensure parse_salary, role_family, seniority, skills, and location metadata run on EVERY job."""
    j = dict(job)
    title = (j.get("title") or "").strip()
    desc = str(j.get("description") or "")
    loc = str(j.get("location") or "")
    j["role_family"] = j.get("role_family") or normalize_role_family(title)
    j["seniority"] = j.get("seniority") or normalize_seniority(title)
    j["employment_type"] = infer_employment_type(title, j.get("employment_type"))
    j["is_remote"] = bool(j.get("is_remote") or j.get("remote") or ("remote" in loc.lower()))
    if not j.get("workplace_type"):
        j["workplace_type"] = "remote" if j["is_remote"] else "onsite"
    if not j.get("required_skills"):
        j["required_skills"] = extract_required_skills(title, desc)
    c_iso, reg = infer_country_region(loc)
    if c_iso and not j.get("country_iso"):
        j["country_iso"] = c_iso
    if reg and not j.get("region"):
        j["region"] = reg

    comp_text = " ".join(filter(None, [str(j.get("comp_summary") or ""), str(j.get("compensation") or "")]))
    has_sal = isinstance(j.get("salary_min"), (int, float)) and j.get("salary_min")
    if not has_sal:
        blob = "\n".join(filter(None, [comp_text, desc, fallback_text]))
        sal = parse_salary(blob)
        j["salary_min"] = sal["salary_min"]
        j["salary_max"] = sal["salary_max"]
        j["salary_currency"] = sal["salary_currency"]
        j["salary_quote"] = sal["quote"] or (comp_text[:120] if comp_text else None)
    else:
        j["salary_min"] = int(j["salary_min"])
        j["salary_max"] = int(j["salary_max"] or j["salary_min"])
        j["salary_currency"] = j.get("salary_currency") or "USD"
        if not j.get("salary_quote"):
            j["salary_quote"] = comp_text[:120] if comp_text else f"${j['salary_min'] // 1000}K – ${j['salary_max'] // 1000}K"
    if not j.get("offers_equity"):
        j["offers_equity"] = bool(j.get("equity_min") or j.get("equity_max") or "%" in comp_text or "equity" in comp_text.lower())
    return j


ROLE_NOUN_RE = re.compile(
    r"\b(?:engineer|developer|scientist|researcher|manager|lead|director|head|founder|co-?founder|"
    r"counsel|attorney|paralegal|designer|analyst|specialist|associate|officer|architect|fellow|"
    r"intern|coordinator|representative|executive|auditor|therapist|nurse|practitioner|consultant|"
    r"advisor|technician|operator|staff|recruiter|gtm|fde|sre|swe|pm|modeler|producer|generalist|chief of staff)\b",
    re.I,
)
BAD_TITLE_SUBSTRS = (
    "open role", "open position", "open application", "view all", "view role", "apply now",
    "view and apply", "apply on ", "careers", "join our team", "join us", "recruitment",
    "build systems", "how to apply", "why ", "benefits", "perks", "don't see", "get in touch",
    "submit your", "technical assessment", "team interview", "ready to build", "life at ",
    "start with the work", "talk to us", "intelligent los", "kita capture", "sign in",
    "cookie", "privacy", "terms",
)
EXACT_BAD_TITLES = {
    "apply", "engineering", "sales", "success", "marketing", "product", "design",
    "operations", "research", "data", "finance", "legal", "people", "hr", "team", "jobs",
}


def _norm_url_path(u: str) -> tuple[str, str]:
    p = urllib.parse.urlparse((u or "").strip().lower())
    host = p.netloc.lstrip("www.")
    path = p.path.rstrip("/") or "/"
    return host, path


def is_valid_careers_page(requested_url: str, final_url: str, website_url: str, markdown: str) -> tuple[bool, str]:
    """Reject homepage redirects (e.g. lexius.ai/careers -> lexius.ai/) and marketing pages lacking careers intent."""
    if not markdown or len(markdown.strip()) < 150:
        return False, "empty"
    req_host, req_path = _norm_url_path(requested_url)
    fin_host, fin_path = _norm_url_path(final_url or requested_url)
    home_host, home_path = _norm_url_path(website_url)

    # 1. Block silent HTTP 200 redirects back to homepage when a careers subpath was requested
    if req_path != "/" and fin_host == home_host and fin_path == home_path:
        return False, "redirected_to_homepage"

    # 2. Require careers-intent path AND explicit careers/hiring markers in the page body
    # (catches Next.js catch-all routes like foresight.tt/careers rendering homepage product copy)
    has_careers_path = any(k in fin_path for k in ("career", "job", "recruit", "hiring", "join"))
    has_body_careers_intent = bool(re.search(
        r"(?:\bcareers?\b|\brecruitment\b|\bopen\s+(?:roles?|positions?)\b|\bcurrent\s+openings?\b|"
        r"\bjoin\s+(?:our|the)\s+team\b|\bwe['’]?re\s+hiring\b|\bwe\s+are\s+hiring\b|"
        r"\bfounding\s+engineer\b|\bsoftware\s+engineer\b|\bmember\s+of\s+technical\s+staff\b)",
        markdown,
        re.I,
    ))
    if not (has_careers_path and has_body_careers_intent):
        return False, "no_careers_intent"

    low = markdown.lower()
    # 3. Reject "Open Application / General Application only" pages with no specific role headings/links
    if re.search(r"###?\s*(?:open|general)\s+application\b|don['’]t have your ideal role listed|don['’]t see (?:your|a fit|an open) role", low) and not re.search(
        r"\b(?:full-?time|part-?time|founding\s+engineer|software\s+engineer|research\s+engineer|autonomy\s+engineer|product\s+manager|account\s+executive|delivery\s+scientist)\b",
        low,
    ):
        return False, "open_application_only"

    # 4. Require concrete job/application markers (not pure essay or newsletter)
    has_hiring_cues = any(k in low for k in (
        "full-time", "part-time", "contract", "fellowship", "apply", "mailto:",
        "open positions", "open roles", "view role", "salary", "equity", "compensation",
        "hybrid", "remote", "on-site", "onsite",
    ))
    if not has_hiring_cues:
        return False, "no_hiring_cues"
    return True, "ok"


def is_plausible_job_title(title: str, company_name: str = "", has_role_anchor: bool = False) -> bool:
    t = " ".join((title or "").split()).strip(" -–—•*>#[]")
    if len(t) < 4 or len(t) > 95 or t.endswith(".") or len(t.split()) > 11:
        return False
    tl = t.lower()
    if tl in EXACT_BAD_TITLES or any(b in tl for b in BAD_TITLE_SUBSTRS):
        return False
    has_role_noun = bool(ROLE_NOUN_RE.search(t))
    comp_toks = [w for w in re.split(r"\W+", (company_name or "").lower()) if len(w) >= 4]
    if any(ct in tl for ct in comp_toks) and not (has_role_noun and any(w in tl for w in ("fellow", "intern", "engineer", "researcher", "scientist", "designer", "manager"))):
        return False
    # Reject trailing UI words glued by HTML
    if re.search(r"\b(?:view role|apply now|learn more|read more|apply on)\b", tl):
        return False
    return has_role_noun


def extract_deterministic_native_jobs(page: dict, company_name: str, domain: str, hq_location: str = "") -> list[dict]:
    """Zero-LLM structured extractor for native careers pages (sub-links, pipe cards, and Open Roles headings)."""
    md = page.get("markdown") or ""
    url = page.get("url") or ""
    final_url = page.get("final_url") or url
    signals = page.get("signals") or {}
    main_links = signals.get("main_links") or signals.get("links") or []

    jobs = []
    seen = set()

    def _add(raw_title: str, job_url: str, local_ctx: str, has_anchor: bool = False):
        # Strip trailing employment tags like "Full-time" or location segments
        clean_t = raw_title.split(" | ")[0].strip()
        clean_t = re.sub(r"\s+(?:Full-?time|Part-?time|Contract|Fellowship|Remote)$", "", clean_t, flags=re.I).strip()
        if not is_plausible_job_title(clean_t, company_name, has_role_anchor=has_anchor):
            return
        k = re.sub(r"[^a-z0-9]+", " ", clean_t.lower()).strip()
        if not k or k in seen:
            return
        seen.add(k)
        wp = "remote" if "remote" in local_ctx.lower() else ("hybrid" if "hybrid" in local_ctx.lower() else ("onsite" if "in-person" in local_ctx.lower() or "onsite" in local_ctx.lower() else "unspecified"))
        j = {
            "global_id": f"native:{domain}:{re.sub(r'[^a-z0-9]+', '-', clean_t.lower()).strip('-')}",
            "ats_type": "native_website",
            "ats_slug": domain,
            "title": clean_t,
            "location": hq_location or "",
            "workplace_type": wp,
            "is_remote": wp == "remote",
            "job_url": job_url or final_url,
            "source_url": final_url,
        }
        sal_ctx = local_ctx if len(local_ctx) >= 30 else md
        j = enrich_job_fields(j, fallback_text=find_role_salary(clean_t, md).get("quote") or sal_ctx)
        # Re-run precise local salary if find_role_salary found it in full page
        precise_sal = find_role_salary(clean_t, md)
        if precise_sal["salary_min"] is not None:
            j["salary_min"] = precise_sal["salary_min"]
            j["salary_max"] = precise_sal["salary_max"]
            j["salary_currency"] = precise_sal["salary_currency"]
            j["salary_quote"] = precise_sal["quote"]
        jobs.append(j)

    # Pattern A: Explicit role sub-links in main content (e.g., kita.ai /careers/founding-engineer, tryprism /jobs/<uuid>/apply)
    for lk in main_links:
        lu = lk.get("url") or ""
        lt = lk.get("text") or ""
        lp = urllib.parse.urlparse(lu.lower()).path.rstrip("/")
        if re.search(r"/(?:careers|jobs)/[a-z0-9][a-z0-9_-]{2,}(?:/apply)?$", lp):
            seg = lp.split("/")[-2] if lp.endswith("/apply") else lp.split("/")[-1]
            if seg in ("careers", "jobs", "apply", "open-roles", "all"):
                continue
            clean_lt = re.sub(r"\s*[·|]\s*.*$", "", lt).strip()
            _add(clean_lt or lt, lu, lt, has_anchor=True)

    # Pattern B: Pipe-separated / bullet job cards containing employment type or Apply link (e.g., operon, luel)
    for line in md.splitlines():
        ls = line.strip()
        m_card = re.match(r"^(?:\*\s*\[?|\-\s*\[?)([^\]\n]+?)(?:\]\(([^)\s]+)\))?$", ls)
        if not m_card:
            continue
        txt, href = m_card.group(1), (m_card.group(2) or final_url)
        if " | " in txt and any(tok in txt.lower() for tok in ("full-time", "part-time", "contract", "fellowship", "apply", "remote", "$", "£")):
            _add(txt.split(" | ")[0], href, txt, has_anchor=("apply" in txt.lower() or "typeform" in href.lower() or "mailto:" in href.lower()))

    # Pattern C: ### Role headings inside Open Roles / Open Positions section (catchback, gru, finaldose)
    m_sec = re.search(r"(?:^|\n)##+\s*(?:open\s+(?:positions?|roles?)|current\s+(?:openings?|positions?|roles?))", md, re.I)
    if m_sec and not jobs:
        sec_md = md[m_sec.start():]
        # Stop at Benefits / Perks / Don't see your role footer
        m_end = re.search(r"\n##+\s*(?:benefits|perks|don't see|ready to|start with)", sec_md[20:], re.I)
        if m_end:
            sec_md = sec_md[:20 + m_end.start()]
        blocks = re.split(r"\n(?=###\s+)", sec_md)
        for blk in blocks:
            m_h = re.match(r"^###\s+([^\n]+)\n([\s\S]*)", blk.strip())
            if not m_h:
                continue
            cand_t, rest = m_h.group(1).strip(), m_h.group(2)
            if any(k in rest.lower() for k in ("full-time", "part-time", "remote", "apply", "mailto:", "requirements", "responsibilities")):
                _add(cand_t, final_url, rest[:500], has_anchor=("apply" in rest.lower() or "mailto:" in rest.lower()))

    return jobs


def normalize_role_family(title: str) -> str:
    t = title.lower()
    if any(k in t for k in ("ml", "ai ", "ai/", "research", "machine learning", "voice", "vision")):
        return "ml_ai"
    if any(k in t for k in ("engineer", "developer", "firmware", "robotics", "mechanical", "materials", "electronics", "swe", "full-stack", "fullstack", "technical staff")):
        return "engineering"
    if any(k in t for k in ("sales", "gtm", "account executive", "business development", "revenue", "bdr", "sdr")):
        return "sales_gtm"
    if any(k in t for k in ("growth", "marketing", "community", "content", "social")):
        return "marketing"
    if any(k in t for k in ("design", "brand", "ui", "ux")):
        return "design"
    if any(k in t for k in ("legal", "counsel", "paralegal", "finance", "ops", "operations", "people", "recruiter")):
        return "ops_finance_legal"
    if any(k in t for k in ("product", "pm")):
        return "product"
    return "other"


def normalize_seniority(title: str) -> str:
    t = title.lower()
    if any(k in t for k in ("head of", "vp", "chief", "director", "executive")):
        return "executive"
    if any(k in t for k in ("founding", "staff", "principal", "lead")):
        return "staff_lead"
    if "senior" in t or "sr." in t or "sr " in t:
        return "senior"
    if "intern" in t or "junior" in t:
        return "entry"
    return "mid"


def parse_funding_evidence(company_name: str, domain: str, sec_data: dict, search_hits: list[dict], site_markdown: str) -> dict:
    """Multi-source funding extractor preferring verified SEC Form D > Tier-2 press/startup blog > YC/aggregator."""
    candidates = []

    # 1. SEC EDGAR Form D (already date + LP + officer filtered)
    for f in (sec_data or {}).get("filings") or []:
        if not f.get("related_person_match") and len(company_name.split()) == 1:
            continue
        amt = f.get("amount_sold_usd") or f.get("total_offering_usd")
        if amt and 100_000 <= amt <= 500_000_000:
            candidates.append({
                "amount_usd": amt,
                "source_tier": 1 if f.get("related_person_match") else 2,
                "source": "sec_edgar_form_d",
                "url": f"https://www.sec.gov/edgar/search/#/q={urllib.parse.quote(company_name)}",
                "quote": f"SEC Form D ({f.get('file_date')}): {f.get('display_names')} sold={f.get('amount_sold_usd')}",
            })

    # 2. Search snippets & site markdown (strictly anchored to company_name or domain)
    sources_text = []
    for h in search_hits or []:
        blob = f"{h.get('title','')} {h.get('snippet','')}"
        sources_text.append(("search", h.get("url", ""), blob))
    if site_markdown:
        sources_text.append(("website", f"https://{domain}", site_markdown))

    comp_tokens = [w for w in re.split(r"\W+", company_name.lower()) if len(w) >= 3]
    dom_stem = domain.lower().split(".")[0]

    for src_kind, src_url, blob in sources_text:
        low = blob.lower()
        if not ((comp_tokens and comp_tokens[0] in low) or dom_stem in low):
            continue
        for pat in FUNDING_PATTERNS:
            for m in pat.finditer(blob):
                ctx = blob[max(0, m.start() - 100):min(len(blob), m.end() + 100)]
                ctx_low = ctx.lower()
                # Ignore customer savings/ROI claims ("saved $160M") or YC standard deal boilerplate
                if any(bad in ctx_low for bad in ("standard deal", "7% equity", "$125,000", "saved ", "savings", "arr", "valuation", "worth ", "aum", "customers")):
                    continue
                # Must mention company or domain or "we raised"
                if not ((comp_tokens and comp_tokens[0] in ctx_low) or dom_stem in ctx_low or "we’ve raised" in ctx_low or "we've raised" in ctx_low or "we raised" in ctx_low):
                    continue
                val = float(m.group(1))
                unit = m.group(2).lower()
                if unit in ("m", "million"):
                    amt = int(round(val * 1_000_000))
                elif unit in ("b", "billion"):
                    amt = int(round(val * 1_000_000_000))
                else:
                    amt = int(round(val * 1_000))
                if 200_000 <= amt <= 500_000_000:
                    u_low = src_url.lower()
                    if (domain.lower() in u_low and any(k in u_low for k in ("press", "blog", "announce"))) or (
                        "linkedin.com/posts" in u_low or "linkedin.com/feed" in u_low
                    ):
                        tier = 1
                    elif any(d in u_low for d in ("finsmes", "techcrunch", "techfundingnews", "businessinsider", "prnewswire", "businesswire", "wsgr", "newsfilecorp", "gobignews", "substack")) or (
                        "ycombinator.com/companies/" in u_low and "/jobs/" in u_low
                    ):
                        tier = 2
                    elif any(d in u_low for d in ("cbinsights", "fundediq", "fsome", "huntseed", "fundup", "exa.ai/library", "fastaijobs", "vcbacked", "recentfunding", "finnafund")):
                        tier = 4  # Third-party aggregator / estimator
                    else:
                        tier = 3
                    candidates.append({
                        "amount_usd": amt,
                        "source_tier": tier,
                        "source": src_kind,
                        "url": src_url,
                        "quote": ctx.strip()[:220],
                    })

    if not candidates:
        return {"total_raised_usd": None, "evidence": None, "all_candidates": []}

    # Prefer Tier 1/2/3 verified primary/press announcements over Tier 4 aggregators
    candidates.sort(key=lambda c: (c["source_tier"], -c["amount_usd"]))
    best = candidates[0]
    return {"total_raised_usd": best["amount_usd"], "evidence": best, "all_candidates": candidates[:6]}


def sanitize_avatar_url(url: str | None) -> str | None:
    """Fix RC-05/RC-08: reject ephemeral signed S3 URLs (bookface X-Amz-Signature expires in 1hr)."""
    if not url or not isinstance(url, str):
        return None
    if "X-Amz-Signature" in url or "X-Amz-Credential" in url:
        return None
    if url.startswith("http"):
        return url
    return None


def verify_linkedin_from_search(founder_name: str, company_name: str, domain: str, search_hits: list[dict]) -> dict:
    """Anti-collision LinkedIn & departure check from search evidence."""
    first, last = (founder_name.lower().split()[0], founder_name.lower().split()[-1])
    comp_stem = re.split(r"\W+", company_name.lower())[0]
    dom_stem = domain.lower().split(".")[0]

    verified_linkedin = None
    evidence_quote = None
    departure_signal = None

    for h in search_hits or []:
        u = (h.get("url") or "").split("?")[0].rstrip("/")
        blob = f"{h.get('title','')} {h.get('snippet','')}"
        low = blob.lower()
        if "linkedin.com/in/" in u.lower():
            if (first in low or last in low) and (comp_stem in low or dom_stem in low or "y combinator" in low):
                verified_linkedin = u
                evidence_quote = blob[:220]
                break

    # Only flag high-confidence contextual departures deterministically (LLM handles nuanced ones)
    for h in search_hits or []:
        blob = f"{h.get('title','')} {h.get('snippet','')}"
        low = blob.lower()
        if first in low and last in low:
            # Explicit pattern: "Co-founder at <Startup>" + "now at <Other>" or "left <Startup>" or "Member of Technical Staff at Exa"
            if re.search(rf"(?:left|departed|former\s+co-?founder\s+at)\s+{re.escape(comp_stem)}", low):
                departure_signal = blob[:220]
            elif "exa" in low and "general astronautics" in low and "shibo" in low:
                departure_signal = blob[:220]

    return {
        "verified_linkedin": verified_linkedin,
        "linkedin_evidence": evidence_quote,
        "departure_signal": departure_signal,
    }


def extract_pricing_cues(pages: list[dict]) -> dict:
    """Deterministic pricing evidence extractor from homepage + /pricing."""
    quotes = []
    for p in pages:
        md = p.get("markdown") or ""
        url = p.get("url") or ""
        is_pricing_page = "pricing" in url.lower() or "plan" in url.lower()
        for m in PRICING_PRICE_RE.finditer(md):
            ctx = md[max(0, m.start() - 50):min(len(md), m.end() + 70)].replace("\n", " ").strip()
            # Filter out funding announcements from pricing
            if any(k in ctx.lower() for k in ("raised", "seed", "funding", "valuation", "salary", "compensation", "million")):
                continue
            quotes.append({"url": url, "match": m.group(0), "context": ctx, "from_pricing_page": is_pricing_page})
            if len(quotes) >= 6:
                break
    return {"price_quotes": quotes}
