"""Deterministic post-LLM grounding, SSRF, and coverage-recovery guardrails."""

from __future__ import annotations

import ipaddress
import json
import re
from typing import Any, Callable
from urllib.parse import urlparse

from .models import FounderRecord, FoundersOutput, StartupClassification
from .tools import BAD_EMAIL_PREFIXES, ROLE_WORDS_RE, clean_person_name, clean_plain_text

_FUNDING_EVIDENCE_RE = re.compile(
    r"(\$\s?\d+(?:\.\d+)?\s?[mkb]|\braised\b|\bfunding\b|\bvaluation\b|\bseed\b|\bseries\s+[a-f]\b)",
    re.I,
)
_EXPLICIT_500K_ROUND_RE = re.compile(
    r"(?:raised|announced|closed|secured)\s+(?:a\s+)?\$?500(?:,000|k)\b|\$500(?:,000|k)\s+(?:pre-?seed|seed|round|funding)\b",
    re.I,
)
_OSS_EVIDENCE_RE = re.compile(r"\b(open[- ]?source|oss|apache[- ]?2|mit license|gpl|agpl|github\.com/)\b", re.I)


def clean_avatar_url(
    raw_url: str,
    social_links: dict[str, str] | None = None,
    yc_avatar_url: str = "",
) -> str:
    """Resolve direct avatar URL strictly in priority: LinkedIn -> X -> GitHub -> YC -> empty."""
    u = (raw_url or "").strip()
    u_low = u.lower()
    smap = social_links or {}
    if u.startswith("https://") and "unavatar.io/linkedin/" in u_low:
        return u
    if u.startswith("https://") and not any(
        tok in u_low
        for tok in (
            "x-amz-expires=",
            "x-amz-signature=",
            "bookface-images.s3.",
            "media.licdn.com",
            "missing.png",
        )
    ):
        return u
    x_url = str(smap.get("x") or "").strip()
    if x_url:
        xh = x_url.rstrip("/").split("/")[-1].lstrip("@")
        if xh and xh not in ("intent", "share", "home", "explore", "search"):
            return f"https://unavatar.io/x/{xh}"
    gh_url = str(smap.get("github") or "").strip()
    if gh_url:
        ghh = gh_url.rstrip("/").split("/")[-1].lstrip("@")
        if ghh:
            return f"https://github.com/{ghh}.png"
    yc_av = (yc_avatar_url or "").strip()
    if yc_av.startswith("https://") and "missing.png" not in yc_av.lower():
        return yc_av
    if u.startswith("https://") and "bookface-images.s3." in u_low and "missing.png" not in u_low:
        return u
    return ""


def is_safe_public_url(url: str) -> bool:
    """Reject non-http(s), loopback, link-local, RFC1918 private, and metadata URLs (SSRF boundary)."""
    u = (url or "").strip()
    if not u:
        return False
    try:
        parsed = urlparse(u)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower().strip(".")
    if not host or host in ("localhost", "ip6-localhost") or host.endswith(".local") or host.endswith(".internal"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
    except ValueError:
        pass
    return True


def _shrink_obj(obj: Any, max_str: int = 280, max_items: int = 12) -> Any:
    if isinstance(obj, str):
        return obj[:max_str]
    if isinstance(obj, list):
        return [_shrink_obj(x, max_str=max_str, max_items=max_items) for x in obj[:max_items]]
    if isinstance(obj, dict):
        return {str(k): _shrink_obj(v, max_str=max_str, max_items=max_items) for k, v in list(obj.items())[:25]}
    return obj


def safe_tool_json(obj: Any, max_str: int = 280, max_items: int = 10) -> str:
    """Truncate leaf fields BEFORE json.dumps so tool responses never break mid-quote or mid-brace."""
    return json.dumps(_shrink_obj(obj, max_str=max_str, max_items=max_items), ensure_ascii=False)


def format_seed_people_bullets(seed_people: list[dict[str, Any]], max_people: int = 12) -> str:
    """Compact bullet representation so co-founders are never lost to mid-JSON truncation."""
    lines: list[str] = []
    for idx, p in enumerate(seed_people[:max_people], 1):
        name = clean_person_name(p.get("full_name") or "") or str(p.get("full_name") or "").strip()
        if not name:
            continue
        parts = [f"- [{idx}] {name}", f"title={p.get('title') or 'Founder'}", f"source={p.get('source') or 'seed'}"]
        if p.get("linkedin_url"):
            parts.append(f"linkedin={p['linkedin_url']}")
        if p.get("twitter_url"):
            parts.append(f"x={p['twitter_url']}")
        if p.get("github_url"):
            parts.append(f"github={p['github_url']}")
        if p.get("location"):
            parts.append(f"loc={p['location']}")
        if p.get("headline"):
            parts.append(f"headline={clean_plain_text(p['headline'])[:110]}")
        if p.get("bio"):
            parts.append(f"bio={clean_plain_text(p['bio'])[:200]}")
        lines.append(" | ".join(parts))
    return "\n".join(lines) if lines else "- (no seed people discovered)"


def apply_startup_guardrails(
    out: StartupClassification,
    evidence_blob: str,
    seed: dict[str, Any],
    home_data: dict[str, Any],
    gh_data: dict[str, Any],
    allowed_emails: list[str],
    merged_seed_socials: dict[str, str],
) -> StartupClassification:
    """Enforce grounding rules in code: literal email evidence, no invented funding/socials, real OSS check."""
    ev_low = (evidence_blob or "").lower()
    allowed_email_set = {e.lower() for e in allowed_emails if e}
    dom_root = re.sub(r"[^a-z0-9]", "", str(seed.get("domain", "")).split(".")[0].lower())

    verified_emails: list[str] = []
    for em in dict.fromkeys(allowed_emails + (out.contact_emails or [])):
        el = (em or "").strip().lower()
        if "@" not in el:
            continue
        local, _, em_dom = el.partition("@")
        if local in BAD_EMAIL_PREFIXES:
            continue
        em_root = re.sub(r"[^a-z0-9]", "", em_dom.split(".")[0])
        domain_ok = em_dom == "gmail.com" or (dom_root and (dom_root in em_root or em_root in dom_root))
        if not domain_ok:
            continue
        if el in allowed_email_set or el in ev_low:
            verified_emails.append(el)
    out.contact_emails = verified_emails[:5]

    if out.total_raised_usd is not None and not _FUNDING_EVIDENCE_RE.search(evidence_blob or ""):
        out.total_raised_usd = None
    elif out.total_raised_usd == 500000 and not _EXPLICIT_500K_ROUND_RE.search(evidence_blob or ""):
        out.total_raised_usd = None

    if out.is_open_source:
        has_gh_proof = int(gh_data.get("github_stars") or 0) >= 20 or bool(gh_data.get("top_repos"))
        has_text_proof = bool(_OSS_EVIDENCE_RE.search(f"{seed.get('tags', '')} {seed.get('one_liner', '')} {ev_low[:4000]}"))
        if not (has_gh_proof or has_text_proof):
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


def _compute_founder_confidence(rec: FounderRecord) -> float:
    srcs = {s.split("+")[0] for s in (rec.sources_used or []) if not s.startswith("llm:")}
    if "yc_data_page" in srcs or "yc_oss" in srcs:
        base = 0.96
    elif len(srcs) >= 2:
        base = 0.90
    elif srcs:
        base = 0.80
    else:
        base = 0.60
    if rec.social_links.get("linkedin") or rec.social_links.get("x"):
        base = min(0.99, base + 0.02)
    return round(base, 2)


def apply_founders_guardrails(
    out: FoundersOutput,
    seed_people: list[dict[str, Any]],
    evidence_blob: str,
    domain: str,
    model_info: str,
    clean_social_fn: Callable[..., dict[str, str]],
    extract_extras_fn: Callable[[str, dict[str, str]], dict[str, str]],
) -> FoundersOutput:
    """Deduplicate, reject ungrounded invented founders, recover omitted seed founders, and calibrate confidence."""
    ev_low = (evidence_blob or "").lower()
    seed_by_name = {
        clean_person_name(p.get("full_name") or "").lower(): p
        for p in seed_people
        if clean_person_name(p.get("full_name") or "")
    }

    kept: dict[str, FounderRecord] = {}
    for f in out.founders or []:
        cname = clean_person_name(f.full_name)
        if not cname or len(cname.split()) < 2:
            continue
        key = cname.lower()
        if key not in seed_by_name and key not in ev_low:
            continue
        f.full_name = cname
        f.bio = clean_plain_text(f.bio)[:600]
        f.headline = clean_plain_text(f.headline)[:220]
        f.social_links = clean_social_fn(
            extract_extras_fn(f.bio, f.social_links),
            allow_personal=True,
            company_domain=domain,
        )
        sp = seed_by_name.get(key)
        yc_av = ""
        if sp:
            if sp.get("linkedin_avatar_url"):
                f.avatar_url = sp["linkedin_avatar_url"]
            elif not f.avatar_url and sp.get("avatar_url"):
                f.avatar_url = sp["avatar_url"]
            yc_av = str(sp.get("yc_avatar_url") or "")
            if not f.location and sp.get("location"):
                f.location = sp["location"]
            if not f.headline and sp.get("headline"):
                f.headline = clean_plain_text(sp["headline"])[:220]
            for s in str(sp.get("source") or "").split("+"):
                if s and s not in f.sources_used:
                    f.sources_used.append(s)
        f.avatar_url = clean_avatar_url(f.avatar_url, f.social_links, yc_avatar_url=yc_av)
        if f"llm:{model_info}" not in f.sources_used:
            f.sources_used.append(f"llm:{model_info}")
        f.confidence = _compute_founder_confidence(f)
        if key not in kept:
            kept[key] = f

    for p in seed_people:
        cname = clean_person_name(p.get("full_name") or "")
        if not cname or len(cname.split()) < 2:
            continue
        title = str(p.get("title") or "Founder").strip()
        if not ROLE_WORDS_RE.search(title):
            continue
        rk = cname.lower()
        if rk in kept:
            continue
        t_low = title.lower()
        is_f = bool(re.search(r"\b(co-?founder|founder)\b", t_low))
        is_c = bool(re.search(r"\b(ceo|chief executive)\b", t_low))
        role_type = "founder_and_ceo" if (is_f and is_c) else ("current_ceo" if is_c else ("founder" if is_f else "executive"))
        raw_smap = dict(p.get("social_links") or {})
        if p.get("linkedin_url"):
            raw_smap.setdefault("linkedin", p["linkedin_url"])
        if p.get("twitter_url"):
            raw_smap.setdefault("x", p["twitter_url"])
        bio = clean_plain_text(p.get("bio") or "")[:600]
        smap = clean_social_fn(extract_extras_fn(bio, raw_smap), allow_personal=True, company_domain=domain)
        srcs = [s for s in str(p.get("source") or "seed").split("+") if s]
        rec = FounderRecord(
            full_name=cname,
            role_type=role_type,
            title=title,
            is_current=True,
            headline=clean_plain_text(p.get("headline") or "")[:220],
            location=str(p.get("location") or ""),
            bio=bio,
            avatar_url=clean_avatar_url(
                str(p.get("linkedin_avatar_url") or p.get("avatar_url") or ""),
                smap,
                yc_avatar_url=str(p.get("yc_avatar_url") or ""),
            ),
            social_links=smap,
            past_companies=list(p.get("past_companies") or [])[:8],
            education=list(p.get("education") or [])[:5],
            is_repeat_founder=False,
            sources_used=srcs,
            evidence_url=str(p.get("evidence_url") or ""),
        )
        rec.confidence = _compute_founder_confidence(rec)
        kept[rk] = rec

    return FoundersOutput(founders=list(kept.values())[:15], notes=out.notes)
