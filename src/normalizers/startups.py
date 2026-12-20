"""Per-source normalizers for Startups (YC, Product Hunt, GitHub, Website, SEC Form D, Wikidata)."""
from __future__ import annotations

import re
from typing import Any

from lxml import etree

from src.fetchers.web import canonical_domain
from src.schemas import StartupRecord


def normalize_yc_oss(raw: dict[str, Any]) -> dict[str, Any]:
    website = (raw.get("website") or "").strip()
    dom = canonical_domain(website)
    status_raw = (raw.get("status") or "Active").strip().lower()
    liveness = "active" if status_raw == "active" else ("acquired" if "acquir" in status_raw else "inactive")
    loc_list = raw.get("all_locations") or ""
    hq = loc_list.split(";")[0].strip() if isinstance(loc_list, str) and loc_list else None
    tags = list(dict.fromkeys([*(raw.get("industries") or []), *(raw.get("tags") or [])]))
    return {
        "domain": dom,
        "name": (raw.get("name") or "").strip(),
        "website_url": website or (f"https://{dom}" if dom else ""),
        "yc_slug": raw.get("slug"),
        "yc_batch": raw.get("batch"),
        "one_liner": (raw.get("one_liner") or "").strip() or None,
        "description": (raw.get("long_description") or "").strip() or None,
        "smart_tags": tags[:15],
        "hq_location": hq,
        "team_size": raw.get("team_size"),
        "liveness_status": liveness,
        "year_founded": raw.get("launched_at"),
    }


def normalize_github_org(raw: dict[str, Any], top_stars: int = 0) -> dict[str, Any]:
    login = raw.get("login")
    return {
        "github_url": f"https://github.com/{login}" if login else None,
        "github_stars": top_stars,
        "is_open_source": bool(raw.get("public_repos", 0) > 0 and top_stars >= 100),
        "hq_location": raw.get("location"),
        "description": raw.get("description"),
        "social_links": {k: v for k, v in {
            "github": f"https://github.com/{login}" if login else None,
            "x": f"https://x.com/{raw['twitter_username']}" if raw.get("twitter_username") else None,
        }.items() if v},
    }


def normalize_website(parsed: dict[str, Any], brand_json: dict[str, Any] | None = None) -> dict[str, Any]:
    if not parsed.get("ok") or parsed.get("is_parked"):
        return {"is_parked": bool(parsed.get("is_parked")), "social_links": {}, "contact_emails": [], "links": []}
    links = parsed.get("links") or []
    socials: dict[str, str] = {}
    for l in links:
        ll = l.lower()
        if "github.com/" in ll and "github" not in socials and not any(x in ll for x in ("/sponsors", "/topics", "/features")):
            socials["github"] = l
        elif any(h in ll for h in ("twitter.com/", "x.com/")) and "x" not in socials:
            socials["x"] = l
        elif "linkedin.com/company/" in ll and "linkedin" not in socials:
            socials["linkedin"] = l
    if isinstance(brand_json, dict):
        for s in (brand_json.get("socialLinks") or brand_json.get("links") or []):
            if isinstance(s, str):
                if "github.com" in s and "github" not in socials: socials["github"] = s
                elif ("x.com" in s or "twitter.com" in s) and "x" not in socials: socials["x"] = s
                elif "linkedin.com" in s and "linkedin" not in socials: socials["linkedin"] = s

    # JSON-LD Organization description
    ld_desc = None
    for item in parsed.get("json_ld") or []:
        if isinstance(item, dict) and item.get("@type") in ("Organization", "Corporation", "SoftwareApplication"):
            if item.get("description"):
                ld_desc = " ".join(str(item["description"]).split())
                break

    desc_cand = parsed.get("meta_desc") or ld_desc or parsed.get("clean_text") or ""
    career_links = [l for l in links if any(k in l.lower() for k in ("/career", "/jobs", "join-us"))][:3]
    return {
        "is_parked": False,
        "title": parsed.get("title"),
        "description": desc_cand[:1200] if desc_cand else None,
        "social_links": socials,
        "contact_emails": parsed.get("emails") or [],
        "career_links": career_links,
        "links": links,
        "raw_html": parsed.get("raw_html") or "",
    }


def parse_sec_form_d_xml(xml_bytes: bytes) -> dict[str, Any]:
    root = etree.fromstring(xml_bytes)
    def tx(path: str) -> str | None:
        el = root.find(path)
        return el.text.strip() if el is not None and el.text else None

    persons = []
    for p in root.findall(".//relatedPersonInfo"):
        fn = (p.findtext("relatedPersonName/firstName") or "").strip()
        ln = (p.findtext("relatedPersonName/lastName") or "").strip()
        rels = [r.text.strip() for r in p.findall("relatedPersonRelationshipList/relationship") if r.text]
        if fn or ln:
            persons.append({"name": f"{fn} {ln}".strip(), "relationships": rels})

    sold = tx(".//offeringData/offeringSalesAmounts/totalAmountSold")
    yr = tx(".//yearOfInc/value")
    return {
        "sec_cik": tx(".//primaryIssuer/cik"),
        "entity_name": tx(".//primaryIssuer/entityName"),
        "country": tx(".//primaryIssuer/issuerAddress/stateOrCountryDescription"),
        "year_founded": int(yr) if yr and yr.isdigit() else None,
        "total_raised_usd": int(float(sold)) if sold and sold.replace(".", "").isdigit() else None,
        "related_persons": persons,
    }


def normalize_producthunt_atom(xml_bytes: bytes) -> list[dict[str, Any]]:
    root = etree.fromstring(xml_bytes)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    out = []
    for e in root.findall("atom:entry", ns):
        link_el = e.find("atom:link", ns)
        href = link_el.attrib.get("href", "") if link_el is not None else ""
        slug = href.rstrip("/").split("/")[-1] if "/products/" in href or "/posts/" in href else None
        out.append({
            "title": e.findtext("atom:title", namespaces=ns) or "",
            "producthunt_slug": slug,
            "url": href,
            "summary": re.sub(r"<[^>]+>", " ", e.findtext("atom:content", namespaces=ns) or "").strip()[:300],
        })
    return out


def merge_startup(
    yc: dict[str, Any],
    web: dict[str, Any] | None = None,
    gh: dict[str, Any] | None = None,
    sec: dict[str, Any] | None = None,
    ph: dict[str, Any] | None = None,
    wd_id: str | None = None,
) -> StartupRecord:
    sources = ["yc_oss"]
    field_sources: dict[str, str] = {"name": "yc_oss", "domain": "yc_oss"}

    desc = yc.get("description")
    desc_src = "yc_oss" if desc else "none"
    if web and web.get("is_parked"):
        liveness = "parked"
    else:
        liveness = yc.get("liveness_status") or "active"

    if (not desc or len(desc) < 60) and web and not web.get("is_parked") and web.get("description"):
        if len(web["description"]) > len(desc or ""):
            desc = web["description"]
            desc_src = "website"
    if not desc and yc.get("one_liner"):
        desc = yc["one_liner"]
        desc_src = "yc_one_liner"
    field_sources["description"] = desc_src

    socials: dict[str, str] = {}
    if web:
        sources.append("website")
        socials.update(web.get("social_links") or {})
    if gh and gh.get("github_url"):
        sources.append("github")
        socials.update(gh.get("social_links") or {})
    if ph and ph.get("producthunt_slug"):
        sources.append("producthunt")
    if sec and sec.get("sec_cik"):
        sources.append("sec_edgar")
    if wd_id:
        sources.append("wikidata")

    rec = StartupRecord(
        domain=yc["domain"],
        name=yc["name"],
        website_url=yc["website_url"],
        yc_slug=yc.get("yc_slug"),
        yc_batch=yc.get("yc_batch"),
        one_liner=yc.get("one_liner"),
        description=desc,
        description_source=desc_src,
        smart_tags=yc.get("smart_tags") or [],
        hq_location=yc.get("hq_location") or (gh or {}).get("hq_location"),
        country=(sec or {}).get("country"),
        total_raised_usd=(sec or {}).get("total_raised_usd"),
        year_founded=(sec or {}).get("year_founded") or yc.get("year_founded"),
        team_size=yc.get("team_size"),
        is_open_source=bool((gh or {}).get("is_open_source")),
        github_url=(gh or {}).get("github_url") or socials.get("github"),
        github_stars=(gh or {}).get("github_stars") or 0,
        producthunt_slug=(ph or {}).get("producthunt_slug"),
        producthunt_votes=(ph or {}).get("votes"),
        sec_cik=(sec or {}).get("sec_cik"),
        wikidata_id=wd_id,
        social_links=socials,
        contact_emails=(web or {}).get("contact_emails") or [],
        liveness_status=liveness,
        data_sources=list(dict.fromkeys(sources)),
        field_sources=field_sources,
    )
    rec.compute_hash()
    return rec
