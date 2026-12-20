"""Unit & quality-gate tests for News, Deals, Events, and discovery_only cohort selection."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from src.normalizers.deals import extract_announced_deals_from_news, parse_fundedthisweek_deals
from src.normalizers.events import (
    parse_developers_events_json,
    parse_luma_events,
    parse_startupevents_json,
    parse_techstars_events_html,
)
from src.normalizers.news import parse_hn_algolia_news, parse_rss_or_atom_news
from src.pipeline import select_due_cohort
from src.schemas import NewsRecord, normalize_canonical_url


def test_canonical_url_strips_tracking_params():
    u = "https://TechCrunch.com/2026/12/18/acme-raises/?utm_source=rss&utm_medium=feed&fbclid=123#comments"
    assert normalize_canonical_url(u) == "https://techcrunch.com/2026/12/18/acme-raises"


def test_news_rss_and_hn_quality_gates():
    rss = b"""<?xml version="1.0"?>
    <rss version="2.0"><channel>
      <item>
        <title>Acme Robotics raises $15M Series A to build warehouse agents</title>
        <link>https://techcrunch.com/2026/12/19/acme-robotics/?utm_source=rss</link>
        <description>&lt;p&gt;Warehouse automation startup Acme Robotics announced funding.&lt;/p&gt;</description>
        <pubDate>Sat, 19 Dec 2026 10:00:00 GMT</pubDate>
        <category>Startups</category>
      </item>
      <item>
        <title>Sponsored Black Friday Coupon Guide 2026</title>
        <link>https://techcrunch.com/2026/12/19/spam</link>
        <description>Spam item</description>
      </item>
    </channel></rss>"""
    recs = parse_rss_or_atom_news(rss, "techcrunch_startups", name_to_domain={"acme": "acmerobotics.ai"})
    assert len(recs) == 1
    assert recs[0].canonical_url == "https://techcrunch.com/2026/12/19/acme-robotics"
    assert recs[0].startup_domain == "acmerobotics.ai"
    assert "<p>" not in (recs[0].summary or "")

    hn = parse_hn_algolia_news({
        "hits": [
            {"objectID": "1", "title": "Show HN: VectorFlow – Open-source agent memory", "url": "https://vectorflow.dev/?ref=hn", "points": 24, "created_at": "2026-12-19T11:00:00Z"},
            {"objectID": "2", "title": "Show HN: Low signal 1-point spam post", "url": "https://spam.example.com", "points": 1, "created_at": "2026-12-19T11:00:00Z"},
        ]
    }, known_domains={"vectorflow.dev"})
    assert len(hn) == 1
    assert hn[0].startup_domain == "vectorflow.dev"


def test_deals_strict_separation_and_quality_gates():
    news_items = [
        NewsRecord(
            canonical_url="https://techcrunch.com/2026/12/19/acme-series-a",
            title="Acme Robotics raises $15M Series A led by Sequoia",
            summary="Led by Sequoia with participation from Y Combinator.",
            source_name="techcrunch_venture",
            startup_domain="acmerobotics.ai",
            published_at="2026-12-19T10:00:00+00:00",
        ),
        NewsRecord(
            canonical_url="https://techcrunch.com/2026/12/19/why-seed-hard",
            title="Why Seed rounds are harder to raise in 2026",
            summary="VCs reflect on market trends.",
            source_name="techcrunch_venture",
        ),
        NewsRecord(
            canonical_url="https://techcrunch.com/2026/12/19/khosla-fund",
            title="Khosla Ventures files to raise $6B across new funds",
            summary="Venture firm filing.",
            source_name="techcrunch_venture",
        ),
        NewsRecord(
            canonical_url="https://techcrunch.com/2026/12/19/goodfire-200m",
            title="Goodfire, one of OpenAI's safety auditors, raises $200M from Seed to Growth",
            summary="AI safety startup raised funding.",
            source_name="techcrunch_startups",
        ),
    ]
    deals = extract_announced_deals_from_news(news_items)
    assert len(deals) == 2
    assert deals[0].deal_type == "announced_round"
    assert deals[0].company_name == "Acme Robotics"
    assert deals[0].amount_usd == 15_000_000
    assert deals[0].round_stage == "Series A"
    assert "Sequoia" in deals[0].lead_investors
    assert deals[1].company_name == "Goodfire"
    assert "Seed" not in deals[1].lead_investors

    ftw_deals, hints = parse_fundedthisweek_deals({
        "topOperatingRaises": [
            {
                "companyName": "Forus Inc.",
                "websiteDomain": "forus.com",
                "websiteUrl": "https://forus.com",
                "isOperatingCompany": True,
                "primaryAmount": 176623286,
                "roundBand": "$50M+ (Growth)",
                "filingDate": "2026-12-16",
                "secFilingUrl": "https://www.sec.gov/Archives/edgar/data/1/0001/doc.xml",
                "atsProvider": "Ashby",
                "companySummary": "Enterprise workflow platform.",
            },
            {
                "companyName": "PDS Parent, Inc.",
                "websiteDomain": "",
                "isOperatingCompany": True,
                "primaryAmount": 138349263,
                "secFilingUrl": "https://www.sec.gov/Archives/edgar/data/2/0002/doc.xml",
            },
        ]
    }, known_domains=set())
    assert len(ftw_deals) == 1
    assert ftw_deals[0].deal_type == "sec_form_d"
    assert ftw_deals[0].startup_domain == "forus.com"
    assert len(hints) == 1 and hints[0]["domain"] == "forus.com"


def test_events_parsers_and_upcoming_relevance_gates():
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    future_iso = (now + timedelta(days=5)).isoformat()
    past_iso = (now - timedelta(days=2)).isoformat()

    luma_evs = parse_luma_events({
        "entries": [
            {"event": {"name": "AI Founders & Builders Demo Night", "start_at": future_iso, "url": "ai-demo", "location_type": "offline", "timezone": "America/Los_Angeles", "geo_address_info": {"city": "San Francisco", "country": "United States"}}, "hosts": [{"name": "Founders Club"}]},
            {"event": {"name": "SAFE CIRCLE • art & reflection", "start_at": future_iso, "url": "art-circle", "location_type": "offline"}},
            {"event": {"name": "AI Startup Hackathon Past", "start_at": past_iso, "url": "old-hack", "location_type": "online"}},
        ]
    }, now=now)
    assert len(luma_evs) == 1
    assert luma_evs[0].canonical_url == "https://lu.ma/ai-demo"
    assert luma_evs[0].city == "San Francisco"

    se_evs = parse_startupevents_json({
        "items": [
            {"title": "MENA Founders Pitch Summit", "fullUrl": "/startup-events-calendar/mena-pitch", "startDate": int((now + timedelta(days=10)).timestamp() * 1000), "location": {"addressTitle": "Dubai, UAE", "addressCountry": "UAE"}, "categories": ["Founders", "MENA"]}
        ]
    }, now=now)
    assert len(se_evs) == 1
    assert se_evs[0].country == "UAE"

    dev_evs = parse_developers_events_json([
        {"name": "AI Engineering Summit", "date": [int((now + timedelta(days=8)).timestamp() * 1000)], "hyperlink": "https://aisummit.dev", "location": "London, UK", "city": "London", "country": "UK", "tags": ["AI"], "status": "open"},
        {"name": "Cancelled Dev Conf", "date": [int((now + timedelta(days=8)).timestamp() * 1000)], "hyperlink": "https://cancel.dev", "tags": ["AI"], "status": "cancelled"},
    ], now=now)
    assert len(dev_evs) == 1

    ts_html = """<html><body>
    <p>Techstars Startup Weekend Valencia</p>
    <p>Feb 19, 2027 – Feb 22, 2027</p>
    <p>Valencia, Spain</p>
    <a href="https://example.com/register-valencia">Register</a>
    </body></html>"""
    ts_evs = parse_techstars_events_html(ts_html, now=now)
    assert len(ts_evs) == 1
    assert ts_evs[0].city == "Valencia"
    assert ts_evs[0].country == "Spain"


def test_discovery_only_cohort_skips_existing_startups():
    cands = [
        {"name": "OldCo", "website": "https://old.ai", "isHiring": True},
        {"name": "NewCo", "website": "https://new.ai", "isHiring": True},
    ]
    existing = {"old.ai": {"domain": "old.ai", "next_due_at": "2020-01-01T00:00:00+00:00", "ats_next_due_at": "2020-01-01T00:00:00+00:00"}}
    cohort, skipped = select_due_cohort(cands, existing, limit=10, discovery_only=True)
    assert [c["name"] for c in cohort] == ["NewCo"]
    assert skipped == 1
