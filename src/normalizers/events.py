"""High-quality Startup Events normalizer (Luma AI/Tech, StartupEvents.org, Techstars, developers.events) with strict upcoming & relevance gates."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import re
from typing import Any

import httpx
from selectolax.lexbor import LexborHTMLParser

from src.schemas import EventRecord, RunReport, clean_plain_text, normalize_canonical_url

STARTUP_EVENT_KW_RE = re.compile(
    r"\b(ai|startup|founder|venture|vc|demo\s*day|hackathon|pitch|saas|tech|developer|agent|llm|cloud|fintech|biotech|robotics|climate|crypto|builders?|devops)\b",
    re.I,
)

LUMA_HUBS: list[tuple[str, float, float]] = [
    ("sf", 37.7749, -122.4194),
    ("nyc", 40.7128, -74.0060),
    ("london", 51.5074, -0.1278),
    ("berlin", 52.5200, 13.4050),
    ("singapore", 1.3521, 103.8198),
]


def _is_upcoming(starts_at_iso: str, now: datetime | None = None) -> bool:
    cur = now or datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(starts_at_iso.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt >= (cur - timedelta(hours=2))
    except Exception:
        return False


def _ms_to_iso(ms: Any) -> str | None:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).isoformat()


def parse_luma_events(payload: dict[str, Any], now: datetime | None = None) -> list[EventRecord]:
    out: list[EventRecord] = []
    for entry in (payload or {}).get("entries") or []:
        ev = entry.get("event") or {}
        title = clean_plain_text(ev.get("name"), 220)
        if len(title) < 6 or not STARTUP_EVENT_KW_RE.search(title):
            continue
        starts_at = ev.get("start_at")
        if not starts_at or not _is_upcoming(starts_at, now=now):
            continue
        slug = (ev.get("url") or "").strip("/")
        if not slug:
            continue
        canon = normalize_canonical_url(f"https://lu.ma/{slug}" if not slug.startswith("http") else slug)
        if not canon:
            continue
        geo = ev.get("geo_address_info") or {}
        hosts = entry.get("hosts") or []
        org = clean_plain_text(hosts[0].get("name"), 100) if hosts and isinstance(hosts[0], dict) else None
        is_online = (ev.get("location_type") == "online")
        rec = EventRecord(
            canonical_url=canon,
            title=title,
            source_name="luma",
            starts_at=starts_at,
            ends_at=ev.get("end_at"),
            timezone=ev.get("timezone") or "UTC",
            is_online=is_online,
            city=clean_plain_text(geo.get("city"), 80) or None,
            country=clean_plain_text(geo.get("country"), 80) or None,
            venue=clean_plain_text(geo.get("address") or geo.get("short_address"), 120) or None,
            organizer_name=org,
            category_tags=["ai_tech_luma"],
        )
        rec.compute_hash()
        out.append(rec)
    return out


def parse_startupevents_json(payload: dict[str, Any], now: datetime | None = None) -> list[EventRecord]:
    out: list[EventRecord] = []
    items = (payload or {}).get("items") or (payload or {}).get("upcoming") or []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = clean_plain_text(item.get("title"), 220)
        if len(title) < 6:
            continue
        starts_at = _ms_to_iso(item.get("startDate"))
        if not starts_at or not _is_upcoming(starts_at, now=now):
            continue
        full_url = item.get("fullUrl") or ""
        if full_url.startswith("/"):
            full_url = f"https://startupevents.org{full_url}"
        canon = normalize_canonical_url(full_url)
        if not canon:
            continue
        loc = item.get("location") or {}
        addr_title = clean_plain_text(loc.get("addressTitle"), 120)
        city = addr_title.split(",")[0].strip() if addr_title else None
        country = clean_plain_text(loc.get("addressCountry"), 80) or (addr_title.split(",")[-1].strip() if "," in addr_title else None)
        cats = [clean_plain_text(c, 40).lower() for c in (item.get("categories") or []) if clean_plain_text(c, 40)][:5]
        rec = EventRecord(
            canonical_url=canon,
            title=title,
            source_name="startupevents_org",
            starts_at=starts_at,
            ends_at=_ms_to_iso(item.get("endDate")),
            timezone="UTC",
            is_online="online" in title.lower() or "virtual" in title.lower(),
            city=city,
            country=country,
            venue=addr_title or None,
            category_tags=cats,
        )
        rec.compute_hash()
        out.append(rec)
    return out


def parse_developers_events_json(items: list[dict[str, Any]], now: datetime | None = None, max_items: int = 40) -> list[EventRecord]:
    out: list[EventRecord] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if (item.get("status") or "").lower() == "cancelled":
            continue
        title = clean_plain_text(item.get("name"), 220)
        if len(title) < 6:
            continue
        dates = item.get("date") or []
        if not isinstance(dates, list) or not dates:
            continue
        starts_at = _ms_to_iso(dates[0])
        if not starts_at or not _is_upcoming(starts_at, now=now):
            continue
        tags = [clean_plain_text(t, 40).lower() for t in (item.get("tags") or []) if clean_plain_text(t, 40)][:5]
        if not (STARTUP_EVENT_KW_RE.search(title) or any(STARTUP_EVENT_KW_RE.search(t) for t in tags)):
            continue
        canon = normalize_canonical_url(item.get("hyperlink"))
        if not canon:
            continue
        loc_raw = clean_plain_text(item.get("location"), 120)
        rec = EventRecord(
            canonical_url=canon,
            title=title,
            source_name="developers_events",
            starts_at=starts_at,
            ends_at=_ms_to_iso(dates[1]) if len(dates) > 1 else None,
            timezone="UTC",
            is_online="online" in loc_raw.lower(),
            city=clean_plain_text(item.get("city"), 80) or None,
            country=clean_plain_text(item.get("country"), 80) or None,
            venue=loc_raw or None,
            category_tags=tags or ["tech_conference"],
        )
        rec.compute_hash()
        out.append(rec)
        if len(out) >= max_items:
            break
    return out


def parse_techstars_events_html(raw_html: str, now: datetime | None = None) -> list[EventRecord]:
    if not raw_html:
        return []
    tree = LexborHTMLParser(raw_html)
    out: list[EventRecord] = []
    date_re = re.compile(r"([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})\s*[–-]\s*([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})")
    text_lines = [ln.strip() for ln in tree.body.text(separator="\n").splitlines() if ln.strip()] if tree.body else []

    reg_links = [
        a.attributes.get("href", "")
        for a in tree.css("a[href]")
        if "register" in a.text(strip=True).lower() and (a.attributes.get("href") or "").startswith("http")
    ]
    link_idx = 0

    for i, ln in enumerate(text_lines):
        if "Techstars Startup Weekend" not in ln or len(ln) > 160:
            continue
        title = clean_plain_text(ln, 200)
        starts_at = None
        ends_at = None
        city = None
        country = None
        for look in text_lines[i + 1:i + 5]:
            dm = date_re.search(look)
            if dm and not starts_at:
                try:
                    d1 = datetime.strptime(dm.group(1), "%b %d, %Y").replace(tzinfo=timezone.utc)
                    d2 = datetime.strptime(dm.group(2), "%b %d, %Y").replace(tzinfo=timezone.utc)
                    starts_at = d1.isoformat()
                    ends_at = d2.isoformat()
                except Exception:
                    pass
            elif "," in look and "Startup Weekend" not in look and not city:
                parts = [p.strip() for p in look.split(",")]
                city = parts[0]
                country = parts[-1] if len(parts) > 1 else None
        if not starts_at or not _is_upcoming(starts_at, now=now):
            continue
        url = reg_links[link_idx] if link_idx < len(reg_links) else f"https://www.techstars.com/events/search#{title.lower().replace(' ', '-')[:40]}"
        if link_idx < len(reg_links):
            link_idx += 1
        canon = normalize_canonical_url(url)
        if not canon:
            continue
        rec = EventRecord(
            canonical_url=canon,
            title=title,
            source_name="techstars",
            starts_at=starts_at,
            ends_at=ends_at,
            timezone="UTC",
            is_online=False,
            city=city,
            country=country,
            organizer_name="Techstars",
            category_tags=["startup_weekend", "pitch"],
        )
        rec.compute_hash()
        out.append(rec)
    return out


async def discover_daily_events(
    client: httpx.AsyncClient,
    report: RunReport,
    existing_urls: set[str] | None = None,
) -> list[EventRecord]:
    seen_urls: set[str] = set(existing_urls or set())
    seen_title_time: set[tuple[str, str]] = set()
    events: list[EventRecord] = []

    def _add_many(recs: list[EventRecord]) -> None:
        for rec in recs:
            tt_key = (re.sub(r"[^a-z0-9]+", "", rec.title.lower()), (rec.starts_at or "")[:16])
            if rec.canonical_url not in seen_urls and tt_key not in seen_title_time:
                seen_urls.add(rec.canonical_url)
                seen_title_time.add(tt_key)
                events.append(rec)

    # 1. Luma public AI & Tech categories across major startup hubs
    luma_ok = 0
    luma_fail = 0
    for _, lat, lng in LUMA_HUBS[:3]:
        for cat in ("cat-ai", "cat-tech"):
            await asyncio.sleep(0.3)
            try:
                lr = await client.get(
                    "https://api.lu.ma/discover/get-paginated-events",
                    params={"discover_category_api_id": cat, "latitude": lat, "longitude": lng, "pagination_limit": 12},
                    timeout=15,
                )
                if lr.status_code == 200:
                    _add_many(parse_luma_events(lr.json()))
                    luma_ok += 1
                else:
                    luma_fail += 1
            except Exception:
                luma_fail += 1
    report.record_api("events:luma", "source", ok=(luma_ok > 0), error=None if luma_ok > 0 else f"{luma_fail}_hub_failures")

    # 2. StartupEvents.org JSON
    try:
        sr = await client.get("https://startupevents.org/startup-events-calendar?format=json", timeout=18)
        if sr.status_code == 200:
            _add_many(parse_startupevents_json(sr.json()))
            report.record_api("events:startupevents_org", "source", ok=True)
        else:
            report.record_api("events:startupevents_org", "source", ok=False, error=f"HTTP {sr.status_code}")
    except Exception as exc:
        report.record_api("events:startupevents_org", "source", ok=False, error=str(exc))

    # 3. Techstars Events
    try:
        tr = await client.get("https://www.techstars.com/events/search", timeout=15)
        if tr.status_code == 200:
            _add_many(parse_techstars_events_html(tr.text))
            report.record_api("events:techstars", "source", ok=True)
        else:
            report.record_api("events:techstars", "source", ok=False, error=f"HTTP {tr.status_code}")
    except Exception as exc:
        report.record_api("events:techstars", "source", ok=False, error=str(exc))

    # 4. developers.events open conference JSON
    try:
        dr = await client.get("https://developers.events/all-events.json", timeout=20)
        if dr.status_code == 200:
            _add_many(parse_developers_events_json(dr.json()))
            report.record_api("events:developers_events", "source", ok=True)
        else:
            report.record_api("events:developers_events", "source", ok=False, error=f"HTTP {dr.status_code}")
    except Exception as exc:
        report.record_api("events:developers_events", "source", ok=False, error=str(exc))

    report.events_total = len(events)
    report.events_gained = len(events)
    return events
