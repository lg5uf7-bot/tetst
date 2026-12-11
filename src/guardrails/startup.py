from __future__ import annotations

import re
from typing import Any

from ..models import StartupClassification
from ..tools import BAD_EMAIL_PREFIXES

_EXPLICIT_500K_ROUND_RE = re.compile(
    r"(?:raised|announced|closed|secured)\s+(?:a\s+)?\$?500(?:,000|k)\b|\$500(?:,000|k)\s+(?:pre-?seed|seed|round|funding)\b",
    re.I,
)
_FUNDING_AMOUNT_RE = re.compile(
    r"(?:raised|funding|round|investment|secured|closed|backed|series\s+[a-f]|seed|pre-?seed|valuation)[^.\n]{0,80}?(\$\s?\d+(?:[.,]\d+)?(?:\s?(?:million|billion|m|b|k))?\b)"
    r"|(\$\s?\d+(?:[.,]\d+)?(?:\s?(?:million|billion|m|b|k))?\b)[^.\n]{0,80}?(?:raised|funding|round|investment|secured|closed|series\s+[a-f]|seed|pre-?seed)",
    re.I,
)
_NEG_FUNDING_RE = re.compile(
    r"\b(?:no\s+(?:external\s+)?funding|without\s+(?:external\s+)?funding|bootstrapped|self[- ]?funded|no\s+funding\s+details)\b",
    re.I,
)
_OSS_POSITIVE_RE = re.compile(
    r"\b(open[- ]?source|open[- ]?core|apache[- ]?2(?:\.0)?|mit\s+license|gplv?[23]?|agpl|bsd\s+license|mpl[- ]?2\.0)\b",
    re.I,
)
_PROPRIETARY_RE = re.compile(r"\b(proprietary|closed[- ]?source|not\s+open[- ]?source)\b", re.I)


def _parse_usd_token(tok: str) -> int | None:
    s = (tok or "").lower().replace("$", "").replace(",", "").strip()
    mult = 1
    if s.endswith("billion"):
        mult = 1_000_000_000
        s = s[:-7].strip()
    elif s.endswith("million"):
        mult = 1_000_000
        s = s[:-7].strip()
    elif s.endswith("b"):
        mult = 1_000_000_000
        s = s[:-1].strip()
    elif s.endswith("m"):
        mult = 1_000_000
        s = s[:-1].strip()
    elif s.endswith("k"):
        mult = 1_000
        s = s[:-1].strip()
    try:
        val = int(round(float(s) * mult))
        return val if val >= 10_000 else None
    except ValueError:
        return None


def extract_funding_amounts(evidence_blob: str) -> list[int]:
    amounts: list[int] = []
    for line in re.split(r"[\n.]+", evidence_blob or ""):
        if _NEG_FUNDING_RE.search(line):
            continue
        for m in _FUNDING_AMOUNT_RE.finditer(line):
            tok = m.group(1) or m.group(2) or ""
            val = _parse_usd_token(tok)
            if val is not None:
                amounts.append(val)
    return amounts


def _email_domain_matches(em_dom: str, company_domain: str) -> bool:
    ed = em_dom.lower().strip(".")
    cd = company_domain.lower().strip(".")
    if not ed or not cd:
        return False
    if ed == "gmail.com":
        return True
    return ed == cd or ed.endswith(f".{cd}")


def apply_startup_guardrails(
    out: StartupClassification,
    evidence_blob: str,
    seed: dict[str, Any],
    home_data: dict[str, Any],
    gh_data: dict[str, Any],
    allowed_emails: list[str],
    merged_seed_socials: dict[str, str],
) -> StartupClassification:
    ev_low = (evidence_blob or "").lower()
    allowed_email_set = {e.lower() for e in allowed_emails if e}
    company_domain = str(seed.get("domain") or "").lower().strip()

    verified_emails: list[str] = []
    for em in dict.fromkeys(allowed_emails + (out.contact_emails or [])):
        el = (em or "").strip().lower()
        if "@" not in el:
            continue
        if el.startswith(BAD_EMAIL_PREFIXES):
            continue
        _, _, em_dom = el.partition("@")
        if not _email_domain_matches(em_dom, company_domain):
            continue
        if el in allowed_email_set or el in ev_low:
            verified_emails.append(el)
    out.contact_emails = verified_emails[:5]

    if out.total_raised_usd is not None:
        if out.total_raised_usd == 500000 and not _EXPLICIT_500K_ROUND_RE.search(evidence_blob or ""):
            out.total_raised_usd = None
        else:
            ev_amounts = extract_funding_amounts(evidence_blob or "")
            if not ev_amounts:
                out.total_raised_usd = None
            else:
                target = int(out.total_raised_usd)
                candidates = ev_amounts + [sum(dict.fromkeys(ev_amounts))]
                if not any(abs(target - c) <= max(1000, int(c * 0.05)) for c in candidates):
                    out.total_raised_usd = None

    if out.is_open_source:
        gh_stars = int(gh_data.get("github_stars") or 0)
        text_sample = f"{seed.get('tags', '')} {seed.get('one_liner', '')} {ev_low[:4000]}"
        has_oss_text = bool(_OSS_POSITIVE_RE.search(text_sample))
        has_proprietary = bool(_PROPRIETARY_RE.search(text_sample))
        has_gh_proof = gh_stars >= 20 and has_oss_text
        if has_proprietary and gh_stars < 100:
            out.is_open_source = False
        elif not (has_gh_proof or (has_oss_text and not has_proprietary)):
            out.is_open_source = False

    clean_socials: dict[str, str] = {}
    for k, url in (out.social_links or {}).items():
        if not url:
            continue
        u_low = url.lower().rstrip("/")
        if url == merged_seed_socials.get(k) or url == gh_data.get("github_url"):
            clean_socials[k] = url
        elif u_low in ev_low or u_low.split("/")[-1] in ev_low:
            clean_socials[k] = url
    out.social_links = clean_socials
    return out
