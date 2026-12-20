"""Per-source normalizers and collision-safe identity resolution for Founders."""
from __future__ import annotations

import re
from typing import Any

from src.schemas import FounderRecord


def name_key(full_name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (full_name or "").strip().lower()).strip("-")


def infer_role_type_code(title: str | None) -> str:
    t = (title or "").lower()
    if any(k in t for k in ("ceo", "chief executive", "president")):
        return "ceo_business"
    if any(k in t for k in ("cto", "chief technology", "chief architect")):
        return "cto_technical"
    return "founder"


def _linkedin_slug(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"linkedin\.com/in/([a-zA-Z0-9._%-]+)", url, re.I)
    return m.group(1).lower().rstrip("/") if m else None


def _x_handle(url: str | None) -> str | None:
    if not url:
        return None
    m = re.search(r"(?:twitter\.com|x\.com)/([a-zA-Z0-9_]+)", url, re.I)
    return m.group(1).lower() if m else None


def _has_identity_conflict(existing: dict[str, Any], incoming_li: str | None, incoming_x: str | None) -> bool:
    """Prevent merging two different individuals who share the same full_name."""
    ex_li = _linkedin_slug(existing.get("socials", {}).get("linkedin"))
    ex_x = _x_handle(existing.get("socials", {}).get("x"))
    if ex_li and incoming_li and ex_li != incoming_li:
        return True
    if ex_x and incoming_x and ex_x != incoming_x:
        return True
    return False


def _allocate_key(bucket: dict[str, dict[str, Any]], base_nk: str, li_slug: str | None, x_h: str | None) -> tuple[str, bool]:
    """Find matching non-conflicting bucket key, or disambiguate (`name_key-2`) if external IDs conflict."""
    if base_nk not in bucket:
        return base_nk, False
    if not _has_identity_conflict(bucket[base_nk], li_slug, x_h):
        return base_nk, False
    idx = 2
    while f"{base_nk}-{idx}" in bucket:
        cand = f"{base_nk}-{idx}"
        if not _has_identity_conflict(bucket[cand], li_slug, x_h):
            return cand, True
        idx += 1
    return f"{base_nk}-{idx}", True


def merge_founders(
    domain: str,
    company_name: str,
    yigi_founders: list[dict[str, Any]] | None = None,
    waas_founders: list[dict[str, Any]] | None = None,
    sec_persons: list[dict[str, Any]] | None = None,
    x_by_handle: dict[str, dict[str, Any]] | None = None,
    gh_by_handle: dict[str, dict[str, Any]] | None = None,
    exa_by_name: dict[str, str] | None = None,
) -> list[FounderRecord]:
    x_map = x_by_handle or {}
    gh_map = gh_by_handle or {}
    exa_map = exa_by_name or {}

    bucket: dict[str, dict[str, Any]] = {}

    for f in yigi_founders or []:
        nm = (f.get("name") or "").strip()
        if not nm:
            continue
        li_slug = _linkedin_slug(f.get("linkedin"))
        xh = _x_handle(f.get("twitter"))
        nk, conflict = _allocate_key(bucket, name_key(nm), li_slug, xh)
        cur = bucket.setdefault(nk, {"full_name": nm, "sources": [], "socials": {}, "past": [], "conflict": False})
        if conflict:
            cur["conflict"] = True
        cur["title"] = cur.get("title") or f.get("role") or "Founder"
        cur["bio"] = cur.get("bio") or (f.get("bio") or "").strip() or None
        cur["avatar_url"] = cur.get("avatar_url") or f.get("avatar")
        if f.get("linkedin"):
            cur["socials"]["linkedin"] = f["linkedin"]
        if f.get("twitter"):
            cur["socials"]["x"] = f["twitter"]
        cur["sources"].append("yc_yigi")

    for wf in waas_founders or []:
        nm = (wf.get("name") or "").strip()
        if not nm:
            continue
        li_slug = _linkedin_slug(wf.get("linkedin"))
        xh = _x_handle(wf.get("twitter"))
        nk, conflict = _allocate_key(bucket, name_key(nm), li_slug, xh)
        cur = bucket.setdefault(nk, {"full_name": nm, "sources": [], "socials": {}, "past": [], "conflict": False})
        if conflict:
            cur["conflict"] = True
        cur["title"] = cur.get("title") or "Founder"
        if not cur.get("bio") and wf.get("bio"):
            cur["bio"] = wf["bio"].strip()
        cur["avatar_url"] = cur.get("avatar_url") or wf.get("avatarUrl")
        if wf.get("linkedin") and "linkedin" not in cur["socials"]:
            cur["socials"]["linkedin"] = wf["linkedin"]
        if wf.get("pastCompanies"):
            cur["past_companies_raw"] = wf["pastCompanies"]
            cur["past"] = [p.strip() for p in str(wf["pastCompanies"]).split(",") if p.strip()]
        if "waas" not in cur["sources"]:
            cur["sources"].append("waas")

    for sp in sec_persons or []:
        if "Executive Officer" not in (sp.get("relationships") or []):
            continue
        nm = (sp.get("name") or "").strip()
        if not nm:
            continue
        nk = name_key(nm)
        if nk not in bucket:
            bucket[nk] = {"full_name": nm, "title": "Executive Officer", "sources": ["sec_edgar"], "socials": {}, "past": [], "conflict": False}
        elif "sec_edgar" not in bucket[nk]["sources"]:
            bucket[nk]["sources"].append("sec_edgar")

    out: list[FounderRecord] = []
    for nk, cur in bucket.items():
        tw_url = cur["socials"].get("x") or ""
        m = re.search(r"(?:twitter\.com|x\.com)/([a-zA-Z0-9_]+)", tw_url)
        x_handle = m.group(1) if m else None
        x_data = x_map.get(x_handle or "", {})
        if x_data:
            cur["sources"].append("x_vxtwitter")

        gh_data = gh_map.get(x_handle or "", {})
        gh_url = f"https://github.com/{gh_data['login']}" if gh_data.get("login") else None
        if gh_url:
            cur["socials"]["github"] = gh_url
            cur["sources"].append("github")

        bio = cur.get("bio")
        bio_src = "primary" if bio and len(bio) >= 40 else ("stub" if bio else "empty")

        if bio_src != "primary":
            if gh_data.get("bio") and len(gh_data["bio"]) > len(bio or ""):
                bio = gh_data["bio"]
                bio_src = "github"
            exa_txt = exa_map.get(cur["full_name"])
            if exa_txt and len(exa_txt) > len(bio or ""):
                bio = exa_txt
                bio_src = "exa_search"
                cur["sources"].append("exa_search")

        out.append(FounderRecord(
            startup_domain=domain,
            name_key=nk,
            full_name=cur["full_name"],
            role_type=infer_role_type_code(cur.get("title")),
            title=cur.get("title") or "Founder",
            location=gh_data.get("location") or x_data.get("location"),
            bio=bio,
            bio_source=bio_src,
            avatar_url=cur.get("avatar_url") or x_data.get("profile_image_url"),
            x_handle=x_handle,
            x_followers=x_data.get("followers_count"),
            github_url=gh_url,
            portfolio_url=gh_data.get("blog") or None,
            social_links=cur["socials"],
            past_companies=cur.get("past") or [],
            is_repeat_founder=any("founder" in p.lower() or "acquired" in p.lower() for p in (cur.get("past") or [])),
            sources_used=list(dict.fromkeys(cur["sources"])),
            field_sources={"bio": bio_src, "past_companies": "waas" if cur.get("past") else "needs_ner"},
            classification_route="review" if cur.get("conflict") else "auto",
            confidence=0.65 if cur.get("conflict") else 0.85,
        ))
    return out
