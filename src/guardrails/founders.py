from __future__ import annotations

import re
from typing import Any, Callable

from ..models import FounderRecord, FoundersOutput
from ..tools import ROLE_WORDS_RE, clean_person_name, clean_plain_text
from .urls import clean_avatar_url

_INVESTOR_OR_NOISE_RE = re.compile(
    r"\b(investor|venture\s+partner|managing\s+partner|general\s+partner|angel\s+investor|advisor|advisory\s+board|board\s+observer|testimonial|customer\s+quote)\b",
    re.I,
)
_REPEAT_FOUNDER_RE = re.compile(
    r"\b(previously\s+(?:co-?)?founded|prior\s+(?:startup|company)|serial\s+(?:entrepreneur|founder)|repeat\s+founder|second-time\s+founder|acquired\s+by|exited)\b",
    re.I,
)


def format_seed_people_bullets(seed_people: list[dict[str, Any]], max_people: int = 12) -> str:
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
        smap = p.get("social_links") or {}
        if isinstance(smap, dict):
            for sk, sv in smap.items():
                if sv and sk not in ("linkedin", "x", "github"):
                    parts.append(f"{sk}={sv}")
        if p.get("location"):
            parts.append(f"loc={p['location']}")
        if p.get("headline"):
            parts.append(f"headline={clean_plain_text(p['headline'])[:110]}")
        if p.get("bio"):
            parts.append(f"bio={clean_plain_text(p['bio'])[:200]}")
        lines.append(" | ".join(parts))
    return "\n".join(lines) if lines else "- (no seed people discovered)"


def _name_has_leader_evidence(name_low: str, evidence_blob: str) -> bool:
    for line in (evidence_blob or "").splitlines():
        if name_low in line.lower():
            if _INVESTOR_OR_NOISE_RE.search(line):
                return False
            if ROLE_WORDS_RE.search(line):
                return True
    return False


def _ground_list_in_evidence(
    items: list[str],
    evidence_blob: str,
    domain: str = "",
    max_items: int = 8,
) -> list[str]:
    ev_low = (evidence_blob or "").lower()
    dom_base = re.sub(r"[^a-z0-9]", "", (domain or "").split(".")[0].lower())
    out: list[str] = []
    for raw in items or []:
        val = clean_plain_text(raw).strip()
        if not val or len(val) < 2:
            continue
        v_low = val.lower()
        v_clean = re.sub(r"[^a-z0-9]", "", v_low)
        if dom_base and (v_clean == dom_base or v_low == (domain or "").lower()):
            continue
        if re.search(rf"(?<!\w){re.escape(v_low)}(?!\w)", ev_low):
            if val not in out:
                out.append(val)
        if len(out) >= max_items:
            break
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
        if key not in seed_by_name and not _name_has_leader_evidence(key, evidence_blob):
            continue
        if _INVESTOR_OR_NOISE_RE.search(f.title or "") and key not in seed_by_name:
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
        raw_av = (f.avatar_url or "").strip()
        ev_low = (evidence_blob or "").lower()
        if raw_av and raw_av.lower() not in ev_low:
            raw_av = ""
        if sp:
            if sp.get("linkedin_avatar_url"):
                raw_av = sp["linkedin_avatar_url"]
            elif sp.get("avatar_url"):
                raw_av = sp["avatar_url"]
            yc_av = str(sp.get("yc_avatar_url") or "")
            if isinstance(sp.get("social_links"), dict) and sp["social_links"]:
                merged_sp_socials = clean_social_fn(
                    {**sp["social_links"], **f.social_links},
                    allow_personal=True,
                    company_domain=domain,
                )
                f.social_links = merged_sp_socials
            if not f.location and sp.get("location"):
                f.location = sp["location"]
            if not f.headline and sp.get("headline"):
                f.headline = clean_plain_text(sp["headline"])[:220]
            for s in str(sp.get("source") or "").split("+"):
                if s and s not in f.sources_used:
                    f.sources_used.append(s)
        person_ev = f"{evidence_blob}\n{f.bio}\n{f.headline}"
        f.past_companies = _ground_list_in_evidence(f.past_companies, person_ev, domain=domain, max_items=8)
        f.education = _ground_list_in_evidence(f.education, person_ev, domain="", max_items=5)
        if f.is_repeat_founder and not _REPEAT_FOUNDER_RE.search(person_ev):
            f.is_repeat_founder = False
        f.avatar_url = clean_avatar_url(
            raw_av,
            f.social_links,
            yc_avatar_url=yc_av,
            allow_unverified_video_fallback=not bool(sp and sp.get("_avatar_probed")),
        )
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
                allow_unverified_video_fallback=not bool(p.get("_avatar_probed")),
            ),
            social_links=smap,
            past_companies=_ground_list_in_evidence(list(p.get("past_companies") or []), f"{evidence_blob}\n{bio}", domain=domain, max_items=8),
            education=_ground_list_in_evidence(list(p.get("education") or []), f"{evidence_blob}\n{bio}", domain="", max_items=5),
            is_repeat_founder=False,
            sources_used=srcs,
            evidence_url=str(p.get("evidence_url") or ""),
        )
        rec.confidence = _compute_founder_confidence(rec)
        kept[rk] = rec

    return FoundersOutput(founders=list(kept.values())[:15], notes=out.notes)
