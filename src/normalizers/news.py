"""High-quality Startup News normalizer (RSS/Atom + Hacker News Algolia Show HN) with copyright-safe summaries and strict spam gates."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
from typing import Any

import httpx
from lxml import etree

from src.fetchers.web import canonical_domain, fetch_with_etag
from src.schemas import NewsRecord, RunReport, clean_plain_text, normalize_canonical_url

NEWS_FEEDS: list[tuple[str, str]] = [
    ("techcrunch_startups", "https://techcrunch.com/category/startups/feed/"),
    ("techcrunch_venture", "https://techcrunch.com/category/venture/feed/"),
    ("crunchbase_news", "https://news.crunchbase.com/feed/"),
    ("eu_startups", "https://www.eu-startups.com/feed/"),
    ("yc_blog", "https://www.ycombinator.com/blog/rss/"),
]

SPAM_TITLE_MARKERS = (
    "sponsored",
    "horoscope",
    "wordle",
    "black friday",
    "cyber monday",
    "deal of the day",
    "gift guide",
    "coupon",
)


def parse_date_iso(raw: str | None) -> str | None:
    if not raw:
        return None
    s = raw.strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        pass
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    except Exception:
        return None


def _is_quality_headline(title: str) -> bool:
    if len(title) < 12:
        return False
    low = title.lower()
    return not any(m in low for m in SPAM_TITLE_MARKERS)


def _match_startup_domain(
    url: str,
    title: str,
    known_domains: set[str],
    name_to_domain: dict[str, str],
) -> str | None:
    dom = canonical_domain(url)
    if dom and dom in known_domains:
        return dom
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]{2,}", title)
    for w in words[:5]:
        d = name_to_domain.get(w.lower())
        if d:
            return d
    return None


def parse_rss_or_atom_news(
    xml_bytes: bytes,
    source_name: str,
    known_domains: set[str] | None = None,
    name_to_domain: dict[str, str] | None = None,
    max_items: int = 30,
) -> list[NewsRecord]:
    if not xml_bytes:
        return []
    kd = known_domains or set()
    n2d = name_to_domain or {}
    root = etree.fromstring(xml_bytes, parser=etree.XMLParser(recover=True))
    out: list[NewsRecord] = []

    items = root.xpath(".//item")
    if not items:
        items = root.xpath(".//*[local-name()='entry']")

    for el in items[:max_items]:
        title = clean_plain_text("".join(el.xpath("./*[local-name()='title']//text()")), max_len=240)
        if not _is_quality_headline(title):
            continue

        link = ""
        link_els = el.xpath("./*[local-name()='link']")
        for le in link_els:
            href = (le.get("href") or "").strip()
            txt = (le.text or "").strip()
            if href.startswith("http"):
                link = href
                break
            if txt.startswith("http"):
                link = txt
                break
        canon = normalize_canonical_url(link)
        if not canon:
            continue

        desc_raw = "".join(el.xpath("./*[local-name()='description']//text() | .//*[local-name()='summary']//text()"))
        summary = clean_plain_text(desc_raw, max_len=400) or None
        pub_raw = "".join(el.xpath("./*[local-name()='pubDate']//text() | .//*[local-name()='published']//text() | .//*[local-name()='updated']//text()"))
        published_at = parse_date_iso(pub_raw)
        cats = [clean_plain_text(c, 40).lower() for c in el.xpath("./*[local-name()='category']//text()") if clean_plain_text(c, 40)]
        tags = list(dict.fromkeys(cats))[:5]

        rec = NewsRecord(
            canonical_url=canon,
            title=title,
            summary=summary,
            source_name=source_name,
            source_type="rss",
            startup_domain=_match_startup_domain(canon, title, kd, n2d),
            topic_tags=tags,
            published_at=published_at,
        )
        rec.compute_hash()
        out.append(rec)
    return out


def parse_hn_algolia_news(
    payload: dict[str, Any],
    known_domains: set[str] | None = None,
    name_to_domain: dict[str, str] | None = None,
    min_points: int = 5,
) -> list[NewsRecord]:
    kd = known_domains or set()
    n2d = name_to_domain or {}
    out: list[NewsRecord] = []
    for hit in (payload or {}).get("hits") or []:
        if not isinstance(hit, dict):
            continue
        pts = int(hit.get("points") or 0)
        if pts < min_points:
            continue
        title = clean_plain_text(hit.get("title"), max_len=240)
        if not _is_quality_headline(title):
            continue
        raw_url = hit.get("url") or f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
        canon = normalize_canonical_url(raw_url)
        if not canon:
            continue
        tags = ["show_hn"]
        if "launch hn" in title.lower():
            tags.append("launch_hn")
        rec = NewsRecord(
            canonical_url=canon,
            title=title,
            summary=clean_plain_text(hit.get("story_text"), max_len=350) or f"Hacker News Show HN ({pts} points)",
            source_name="hn_show_hn",
            source_type="api",
            startup_domain=_match_startup_domain(canon, title, kd, n2d),
            topic_tags=tags,
            published_at=parse_date_iso(hit.get("created_at")),
        )
        rec.compute_hash()
        out.append(rec)
    return out


async def discover_daily_news(
    client: httpx.AsyncClient,
    report: RunReport,
    known_domains: set[str] | None = None,
    name_to_domain: dict[str, str] | None = None,
    existing_urls: set[str] | None = None,
    etag_cache: dict[str, dict[str, str]] | None = None,
) -> tuple[list[NewsRecord], dict[str, bytes]]:
    """Fetch all approved News RSS feeds (with ETag) + HN Show HN. Returns (new_news_records, raw_rss_bytes_by_source)."""
    seen_urls: set[str] = set(existing_urls or set())
    discovered: list[NewsRecord] = []
    raw_feeds: dict[str, bytes] = {}
    etags = etag_cache or {}

    for src_name, url in NEWS_FEEDS:
        prev = etags.get(src_name) or {}
        res = await fetch_with_etag(client, url, prev_etag=prev.get("etag"), prev_last_modified=prev.get("last_modified"))
        if res.get("not_modified"):
            report.feed_etag_skips += 1
            report.record_api(f"news:{src_name}", "source", ok=True, note="304 Not Modified")
            continue
        if res["status"] == 200 and res["content"]:
            raw_feeds[src_name] = res["content"]
            recs = parse_rss_or_atom_news(res["content"], src_name, known_domains=known_domains, name_to_domain=name_to_domain)
            report.record_api(f"news:{src_name}", "source", ok=True)
            for rec in recs:
                if rec.canonical_url not in seen_urls:
                    seen_urls.add(rec.canonical_url)
                    discovered.append(rec)
        else:
            report.record_api(f"news:{src_name}", "source", ok=False, error=res.get("error") or f"HTTP {res['status']}")

    try:
        hn_r = await client.get("https://hn.algolia.com/api/v1/search_by_date?tags=show_hn&hitsPerPage=30", timeout=15)
        if hn_r.status_code == 200:
            recs = parse_hn_algolia_news(hn_r.json(), known_domains=known_domains, name_to_domain=name_to_domain)
            report.record_api("news:hn_show_hn", "source", ok=True)
            for rec in recs:
                if rec.canonical_url not in seen_urls:
                    seen_urls.add(rec.canonical_url)
                    discovered.append(rec)
        else:
            report.record_api("news:hn_show_hn", "source", ok=False, error=f"HTTP {hn_r.status_code}")
    except Exception as exc:
        report.record_api("news:hn_show_hn", "source", ok=False, error=str(exc))

    report.news_total = len(discovered)
    report.news_gained = len(discovered)
    return discovered, raw_feeds
