"""High-quality Startup Deals normalizer:
- Strictly separates `announced_round` (funding RSS) from `sec_form_d` (FundedThisWeek / SEC EDGAR)
- Rejects holding shells / SPVs without operating website domains and vague opinion headlines
- Surfaces newly discovered hiring startup domains for startup discovery
"""
from __future__ import annotations

import re
from typing import Any

import httpx

from src.fetchers.web import canonical_domain
from src.normalizers.news import parse_date_iso, parse_rss_or_atom_news
from src.schemas import DealRecord, NewsRecord, RunReport, clean_plain_text, normalize_canonical_url

FUNDING_VERB_RE = re.compile(
    r"\b(raises?|raised|secures?|secured|closes?|closed|lands?|landed|bags?|nabs?|picks?\s+up|snags?|announces?|announced)\b",
    re.I,
)
AMOUNT_RE = re.compile(r"([\$€£])\s*(\d+(?:\.\d+)?)\s*(B|billion|M|million|K|thousand)\b", re.I)
STAGE_RE = re.compile(
    r"\b(Pre-Seed|Seed|Series\s+[A-F](?:\d+)?|Growth|Bridge|Convertible\s+Note|Venture\s+Round)\b",
    re.I,
)
INVESTOR_RE = re.compile(
    r"\b(?:led\s+by|backed\s+by|from)\s+([A-Z][A-Za-z0-9&.\- ]{2,45}?)(?=,|\.|;| with | to | in | for |$)"
)
BAD_DEAL_TITLE_RE = re.compile(
    r"^(why|how|what|top\s+\d+|this\s+week|weekly|the\s+biggest|meet\s+the|exclusive:\s*why)\b",
    re.I,
)
VC_FUND_TITLE_RE = re.compile(
    r"\b(ventures|capital|equity|fund\s+[ivx\d]+|new\s+fund|first\s+fund|investor|t\.\s*rowe\s*price|files\s+to\s+raise)\b",
    re.I,
)
GENERIC_SUBJECT_RE = re.compile(
    r"^(ex-|former|three|two|four|founder|founders|researcher|researchers|a\s+startup|the\s+startup)\b",
    re.I,
)
BAD_INVESTOR_WORDS = {"seed", "pre-seed", "series", "growth", "angel", "founders", "investors", "funding"}

FX_TO_USD = {"$": ("USD", 1.0), "€": ("EUR", 1.08), "£": ("GBP", 1.27)}


def _parse_amount(text: str) -> tuple[int | None, str]:
    m = AMOUNT_RE.search(text or "")
    if not m:
        return None, "USD"
    sym, num_s, unit = m.groups()
    curr, fx = FX_TO_USD.get(sym, ("USD", 1.0))
    val = float(num_s)
    u = unit.lower()
    mult = 1_000_000_000 if u.startswith("b") else (1_000_000 if u.startswith("m") else 1_000)
    return int(round(val * mult * fx)), curr


def _extract_company_from_headline(title: str) -> str:
    m = re.match(
        r"^(?:Exclusive:\s*)?(.+?)\s+(?:raises?|raised|secures?|secured|closes?|closed|lands?|landed|bags?|nabs?|picks?\s+up|snags?|announces?|announced)\b",
        title,
        re.I,
    )
    if not m:
        return ""
    cand = m.group(1).strip(" :-–—\"'‘’“”")
    # Strip trailing appositive clauses like "Goodfire, one of OpenAI's safety auditors," -> "Goodfire"
    if "," in cand:
        parts = [p.strip() for p in cand.split(",") if p.strip()]
        # If leading clause is "With over 1,000 corporate customers, simpleclub", take last part; else take first
        if parts and re.match(r"^(with|after|amid|following|backed|founded)\b", parts[0], re.I) and len(parts) > 1:
            cand = parts[-1]
        elif parts:
            cand = parts[0]
    # Strip leading descriptor phrases like "Munich-based enmacc", "AI search startup Exa", "Spend management platform Payhawk"
    cand = re.sub(
        r"^(?:.+?\s+)?(?:startup|company|platform|maker|app|firm|developer)\s+",
        "",
        cand,
        flags=re.I,
    ).strip()
    cand = re.sub(r"^[A-Z][a-z]+-based\s+", "", cand).strip()
    if len(cand) < 2 or len(cand.split()) > 5 or GENERIC_SUBJECT_RE.search(cand):
        return ""
    return cand


def extract_announced_deals_from_news(
    news_items: list[NewsRecord],
    name_to_domain: dict[str, str] | None = None,
) -> list[DealRecord]:
    n2d = name_to_domain or {}
    out: list[DealRecord] = []
    seen: set[str] = set()

    for n in news_items:
        if n.canonical_url in seen:
            continue
        if BAD_DEAL_TITLE_RE.search(n.title):
            continue
        if not FUNDING_VERB_RE.search(n.title):
            continue

        company = _extract_company_from_headline(n.title)
        if not company or VC_FUND_TITLE_RE.search(company) or VC_FUND_TITLE_RE.search(n.title.split(" raises")[0]):
            continue

        combined = f"{n.title}. {n.summary or ''}"
        amt_usd, curr = _parse_amount(combined)
        st_m = STAGE_RE.search(combined)
        stage = st_m.group(1).title() if st_m else None
        if amt_usd is None and stage is None:
            continue  # Require concrete amount OR explicit round stage

        investors = [
            inv for inv in (clean_plain_text(m.group(1), 60) for m in INVESTOR_RE.finditer(combined))
            if inv and inv.lower() not in BAD_INVESTOR_WORDS and not inv.lower().startswith("series ")
        ][:3]
        matched_dom = n.startup_domain or n2d.get(company.lower())

        rec = DealRecord(
            canonical_url=n.canonical_url,
            company_name=company,
            startup_domain=matched_dom,
            deal_type="announced_round",
            round_stage=stage,
            amount_usd=amt_usd,
            original_currency=curr,
            lead_investors=investors,
            source_name=n.source_name,
            summary=n.summary,
            announced_at=n.published_at,
            confidence=0.90 if (amt_usd and stage) else 0.80,
        )
        rec.compute_hash()
        seen.add(rec.canonical_url)
        out.append(rec)
    return out


def parse_fundedthisweek_deals(
    payload: dict[str, Any],
    known_domains: set[str] | None = None,
) -> tuple[list[DealRecord], list[dict[str, str]]]:
    """Parse FundedThisWeek operating SEC Form D JSON strictly (`deal_type='sec_form_d'`).
    Returns (deals, discovered_startup_hints).
    """
    kd = known_domains or set()
    deals: list[DealRecord] = []
    discovered_hints: list[dict[str, str]] = []

    for row in (payload or {}).get("topOperatingRaises") or []:
        if not isinstance(row, dict):
            continue
        if not row.get("isOperatingCompany"):
            continue
        dom = canonical_domain(row.get("websiteDomain") or row.get("websiteUrl") or "")
        name = clean_plain_text(row.get("companyName"), 120)
        if not name or not dom:
            # Quality gate: skip shell / parent / SPV filers without a verified operating website domain
            continue

        sec_url = normalize_canonical_url(row.get("secFilingUrl") or row.get("secIndexUrl"))
        if not sec_url:
            continue

        amt = row.get("primaryAmount") or row.get("totalAmountSold")
        amt_int = int(amt) if isinstance(amt, (int, float)) and amt > 0 else None
        if not amt_int:
            continue

        stage = clean_plain_text(row.get("roundBand") or row.get("filingStageLabel") or "Form D", 60)
        rec = DealRecord(
            canonical_url=sec_url,
            company_name=name,
            startup_domain=dom if dom in kd else dom,
            deal_type="sec_form_d",
            round_stage=stage,
            amount_usd=amt_int,
            original_currency="USD",
            lead_investors=[],
            source_name="fundedthisweek_sec_form_d",
            summary=clean_plain_text(row.get("companySummary"), 400) or None,
            announced_at=parse_date_iso(row.get("filingDate")),
            confidence=0.92,
        )
        rec.compute_hash()
        deals.append(rec)

        if dom not in kd:
            discovered_hints.append({
                "domain": dom,
                "name": name,
                "website": row.get("websiteUrl") or f"https://{dom}",
                "ats_provider": (row.get("atsProvider") or "").lower(),
                "careers_url": row.get("careersBoardUrl") or "",
                "summary": clean_plain_text(row.get("companySummary"), 250),
            })
    return deals, discovered_hints


async def discover_daily_deals(
    client: httpx.AsyncClient,
    report: RunReport,
    news_items: list[NewsRecord],
    known_domains: set[str] | None = None,
    name_to_domain: dict[str, str] | None = None,
    existing_urls: set[str] | None = None,
) -> tuple[list[DealRecord], list[dict[str, str]]]:
    seen_urls: set[str] = set(existing_urls or set())
    deals: list[DealRecord] = []
    discovered_hints: list[dict[str, str]] = []

    for d in extract_announced_deals_from_news(news_items, name_to_domain=name_to_domain):
        if d.canonical_url not in seen_urls:
            seen_urls.add(d.canonical_url)
            deals.append(d)

    try:
        r = await client.get("https://fundedthisweek.com/data/newly-funded-this-week.json", timeout=15)
        if r.status_code == 200:
            ftw_deals, hints = parse_fundedthisweek_deals(r.json(), known_domains=known_domains)
            report.record_api("deals:fundedthisweek", "source", ok=True)
            for d in ftw_deals:
                if d.canonical_url not in seen_urls:
                    seen_urls.add(d.canonical_url)
                    deals.append(d)
            discovered_hints.extend(hints)
        else:
            report.record_api("deals:fundedthisweek", "source", ok=False, error=f"HTTP {r.status_code}")
    except Exception as exc:
        report.record_api("deals:fundedthisweek", "source", ok=False, error=str(exc))

    report.deals_total = len(deals)
    report.deals_gained = len(deals)
    return deals, discovered_hints
